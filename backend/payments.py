"""Order state transitions and a signed-event inbox. No network calls in transactions."""

import re
import secrets
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from api_common import ApiError
from database import parse_time, utcnow

PRICE_CNY = 990
CURRENCY = "cny"
SESSION_EVENTS = frozenset({
    "checkout.session.completed", "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed", "checkout.session.expired",
})
ADJUSTMENT_EVENTS = frozenset({"charge.refunded", "charge.dispute.created"})


def _string_id(value, prefix):
    return isinstance(value, str) and re.fullmatch(re.escape(prefix) + r"[a-zA-Z0-9_]{1,150}", value) is not None


def _our_order(value):
    return isinstance(value, str) and re.fullmatch(r"SA[0-9a-f]{20,72}", value, re.IGNORECASE) is not None


def present(order):
    return {k: order[k] for k in ("order_no", "amount", "currency", "status", "plan_type", "paid_at", "created_at")}


class Orders:
    def __init__(self, db, livemode):
        self.db = db
        self.livemode = livemode

    def new(self, user_id, key):
        now = utcnow()
        order_no = "SA" + now.strftime("%Y%m%d%H%M%S") + secrets.token_hex(10)
        with self.db.write() as conn:
            existing = conn.execute("SELECT * FROM orders WHERE user_id=? AND request_key=?", (user_id, key)).fetchone()
            if existing is not None:
                return existing
            conn.execute(
                """INSERT INTO orders(order_no,user_id,amount,currency,status,plan_type,request_key,created_at,updated_at)
                   VALUES(?,?,?,?,'creating','monthly',?,?,?)""",
                (order_no, user_id, PRICE_CNY, CURRENCY, key, now.isoformat(), now.isoformat()),
            )
            return conn.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()

    def bind(self, order_no, session_id):
        if not _string_id(session_id, "cs_"):
            raise ApiError(502, "CHECKOUT_INVALID", "支付会话数据无效")
        with self.db.write() as conn:
            order = conn.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()
            if order is None or order["stripe_session_id"] not in {None, session_id}:
                raise ApiError(409, "ORDER_CONFLICT", "支付会话和本地订单不匹配")
            conn.execute("""UPDATE orders SET stripe_session_id=?,
                status=CASE WHEN status='creating' THEN 'pending' ELSE status END, updated_at=?
                WHERE id=?""", (session_id, utcnow().isoformat(), order["id"]))

    def creation_failed(self, order_no):
        with self.db.write() as conn:
            conn.execute("""UPDATE orders SET status='creation_failed',updated_at=?
                WHERE order_no=? AND status='creating' AND stripe_session_id IS NULL""", (utcnow().isoformat(), order_no))

    def find(self, user_id, order_no):
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM orders WHERE user_id=? AND order_no=?", (user_id, order_no)).fetchone()
            if row is None:
                raise ApiError(404, "ORDER_NOT_FOUND", "订单不存在")
            return present(row)

    def list(self, user_id, cursor, limit):
        with self.db.connection() as conn:
            anchor = conn.execute(
                "SELECT created_at,id FROM orders WHERE user_id=? AND order_no=?", (user_id, cursor)
            ).fetchone() if cursor else None
            if cursor and anchor is None:
                raise ApiError(400, "INVALID_CURSOR", "无效的订单分页标识")
            params = [user_id]
            cond = ""
            if anchor:
                cond = " AND (created_at,id)<(?,?)"
                params += [anchor["created_at"], anchor["id"]]
            rows = conn.execute(
                "SELECT * FROM orders WHERE user_id=?" + cond + " ORDER BY created_at DESC,id DESC LIMIT ?",
                (*params, limit + 1),
            ).fetchall()
        return [present(r) for r in rows[:limit]], rows[limit - 1]["order_no"] if len(rows) > limit else None

    def pending(self, *, after=0, limit=30):
        with self.db.connection() as conn:
            return conn.execute("""SELECT * FROM orders WHERE status IN ('creating','pending','expired')
                AND stripe_session_id IS NOT NULL AND id>? ORDER BY id LIMIT ?""", (after, limit)).fetchall()

    def handle(self, event_id, event_type, obj, livemode):
        if event_type not in SESSION_EVENTS | ADJUSTMENT_EVENTS:
            return "ignored"
        now = utcnow()
        with self.db.write() as conn:
            prior = conn.execute("SELECT verdict FROM stripe_events WHERE event_id=?", (event_id,)).fetchone()
            if prior and prior["verdict"] != "retry":
                return prior["verdict"]
            order_no = (obj.get("metadata") or {}).get("order_no")
            if not _our_order(order_no):
                order_no = None
            conn.execute("""INSERT INTO stripe_events(event_id,event_type,order_no,verdict,updated_at)
                            VALUES(?,?,?,'retry',?) ON CONFLICT(event_id) DO NOTHING""",
                         (event_id, event_type, order_no, now.isoformat()))
            if livemode is not self.livemode or obj.get("livemode", livemode) is not self.livemode:
                verdict, reason = "review", "mode_mismatch"
            elif event_type in SESSION_EVENTS:
                verdict, reason = self._session(conn, obj, order_no, event_type, now)
            else:
                verdict, reason = self._adjust(conn, obj, order_no, event_type, event_id, now)
            conn.execute("UPDATE stripe_events SET verdict=?,reason=?,updated_at=? WHERE event_id=?",
                         (verdict, reason, now.isoformat(), event_id))
            return verdict

    def _session(self, conn, obj, order_no, event_type, now):
        if obj.get("object") != "checkout.session" or not _string_id(obj.get("id"), "cs_"):
            return "review", "invalid_session"
        session = obj["id"]
        order = conn.execute("SELECT * FROM orders WHERE stripe_session_id=?", (session,)).fetchone()
        if order is None and order_no:
            order = conn.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()
        if order is None:
            return ("retry", "order_pending_binding") if order_no else ("ignored", "unrelated")
        metadata = obj.get("metadata") or {}
        if (order_no != order["order_no"] or order["stripe_session_id"] not in {None, session}
                or metadata.get("user_id") != str(order["user_id"])
                or metadata.get("plan_type") != order["plan_type"]
                or obj.get("client_reference_id") != str(order["user_id"])
                or obj.get("mode") != "payment"):
            return "review", "order_binding_mismatch"
        if obj.get("payment_status") != "paid":
            if obj.get("amount_total") != order["amount"] or obj.get("currency") != order["currency"]:
                return "review", "unpaid_snapshot_mismatch"
            if event_type in {"checkout.session.expired", "checkout.session.async_payment_failed"}:
                target = "expired" if event_type.endswith("expired") else "payment_failed"
                conn.execute("""UPDATE orders SET status=?,stripe_session_id=?,updated_at=?
                              WHERE id=? AND status IN ('creating','pending')""",
                             (target, session, now.isoformat(), order["id"]))
            elif order["status"] == "creating":
                conn.execute("""UPDATE orders SET status='pending',stripe_session_id=?,updated_at=?
                              WHERE id=?""", (session, now.isoformat(), order["id"]))
            return "processed", "not_paid"
        if event_type not in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
            return "ignored", "not_fulfillment"
        intent = obj.get("payment_intent")
        if (type(obj.get("amount_total")) is not int or obj["amount_total"] != order["amount"]
                or obj.get("currency") != order["currency"] or not _string_id(intent, "pi_")
                or order["plan_type"] not in {"monthly", "yearly"}):
            return "review", "payment_snapshot_mismatch"
        if order["status"] in {"paid", "refunded"}:
            if order["stripe_payment_intent_id"] == intent:
                return "processed", "already_applied"
            return "review", "intent_mismatch"
        used = conn.execute("SELECT 1 FROM orders WHERE stripe_payment_intent_id=? AND id<>?", (intent, order["id"])).fetchone()
        if used:
            return "review", "intent_already_used"
        changed = conn.execute("""UPDATE orders SET status='paid',stripe_session_id=?,
                        stripe_payment_intent_id=?,paid_at=?,updated_at=?
                    WHERE id=? AND status IN ('creating','pending','expired','payment_failed')""",
                               (session, intent, now.isoformat(), now.isoformat(), order["id"])).rowcount
        if changed != 1:
            return "review", "invalid_order_state"
        user = conn.execute("SELECT is_vip, vip_expire_at FROM users WHERE id=?", (order["user_id"],)).fetchone()
        conn.execute("INSERT OR IGNORE INTO vip_baselines VALUES(?,?)",
                     (order["user_id"], user["vip_expire_at"] if user["is_vip"] else None))
        conn.execute("INSERT INTO entitlement_grants VALUES(?,?,?,?,?,NULL)",
                     (order["id"], order["user_id"], intent, now.isoformat(), 12 if order["plan_type"] == "yearly" else 1))
        self._recompute(conn, order["user_id"], now)
        return "processed", "entitlement_applied"

    def _adjust(self, conn, obj, order_no, event_type, event_id, now):
        intent = obj.get("payment_intent")
        if not _string_id(intent, "pi_"):
            return "ignored", "no_payment_intent"
        order = conn.execute("SELECT * FROM orders WHERE stripe_payment_intent_id=?", (intent,)).fetchone()
        if order is None:
            return ("retry", "awaiting_payment") if order_no else ("ignored", "unrelated")
        if order_no and order_no != order["order_no"]:
            return "review", "order_binding_mismatch"
        if event_type == "charge.dispute.created":
            return "review", "dispute_manual_review"
        if (obj.get("object") != "charge" or obj.get("refunded") is not True
                or obj.get("amount_refunded") != order["amount"] or obj.get("currency") != order["currency"]):
            return "review", "refund_manual_review"
        grant = conn.execute("SELECT * FROM entitlement_grants WHERE order_id=?", (order["id"],)).fetchone()
        if grant is None:
            return "review", "legacy_refund_manual_review"
        if grant["revoked_at"]:
            return "processed", "already_reversed"
        conn.execute("INSERT INTO entitlement_adjustments VALUES(?,'full_refund',?,?)",
                     (order["id"], event_id, now.isoformat()))
        conn.execute("UPDATE entitlement_grants SET revoked_at=? WHERE order_id=?", (now.isoformat(), order["id"]))
        conn.execute("UPDATE orders SET status='refunded',updated_at=? WHERE id=?", (now.isoformat(), order["id"]))
        self._recompute(conn, order["user_id"], now)
        return "processed", "entitlement_reversed"

    @staticmethod
    def _recompute(conn, user_id, now):
        baseline = conn.execute("SELECT expires_at FROM vip_baselines WHERE user_id=?", (user_id,)).fetchone()
        expiry = parse_time(baseline["expires_at"]) if baseline else None
        grants = conn.execute("""SELECT granted_at,months FROM entitlement_grants
                 WHERE user_id=? AND revoked_at IS NULL ORDER BY granted_at,order_id""", (user_id,))
        for grant in grants:
            issued = parse_time(grant["granted_at"])
            expiry = max(expiry, issued) + relativedelta(months=grant["months"]) if expiry else issued + relativedelta(months=grant["months"])
        conn.execute("UPDATE users SET is_vip=?,vip_expire_at=?,updated_at=? WHERE id=?",
                     (bool(expiry and expiry > now), expiry.isoformat() if expiry else None, now.isoformat(), user_id))

    @staticmethod
    def may_retry_creation(order):
        created = parse_time(order["created_at"])
        # Do not re-issue an indeterminate checkout after Stripe's minimum idempotency window.
        return bool(created and utcnow() - created < timedelta(hours=20))
