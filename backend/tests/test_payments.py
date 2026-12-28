import hmac
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import stripe
from dateutil.relativedelta import relativedelta

from database import parse_time, utcnow
from main import create_app
from payments import Orders, _our_order, _string_id
from stripe_gateway import valid_checkout_url


def session(order, label):
    return {
        "id": "cs_test_" + label, "object": "checkout.session", "mode": "payment", "livemode": False,
        "payment_status": "paid", "amount_total": order["amount"], "currency": order["currency"],
        "payment_intent": "pi_" + label, "client_reference_id": str(order["user_id"]),
        "metadata": {"order_no": order["order_no"], "user_id": str(order["user_id"]), "plan_type": order["plan_type"]},
    }


def test_payment_retries_and_parallel_renewals_use_one_ledger_entry_each(svc, account):
    user, _ = account
    first = svc.orders.new(user["id"], "purchase_idempotency_A")
    assert first["id"] == svc.orders.new(user["id"], "purchase_idempotency_A")["id"]
    second = svc.orders.new(user["id"], "purchase_idempotency_B")
    a, b = session(first, "a"), session(second, "b")
    barrier = threading.Barrier(4)

    def send(item):
        barrier.wait(timeout=10)
        return svc.orders.handle(item[0], "checkout.session.completed", item[1], False)

    with ThreadPoolExecutor(4) as pool:
        verdicts = list(pool.map(send, [("evt_a", a), ("evt_a", a), ("evt_different", a), ("evt_b", b)]))
    assert verdicts == ["processed"] * 4
    with svc.db.connection() as conn:
        grants = conn.execute("SELECT * FROM entitlement_grants ORDER BY granted_at").fetchall()
        assert len(grants) == 2
        assert conn.execute("SELECT COUNT(*) FROM stripe_events").fetchone()[0] == 3
    assert all(x["user_id"] == user["id"] for x in grants)
    calculated = (parse_time(grants[0]["granted_at"]) + relativedelta(months=1)) + relativedelta(months=1)
    assert parse_time(svc.db.get_user(user["id"])["vip_expire_at"]) == calculated
    assert svc.orders.find(user["id"], second["order_no"])["status"] == "paid"


def test_mismatched_payment_is_reviewed_and_full_refund_is_applied_once(svc, account):
    user, _ = account
    order = svc.orders.new(user["id"], "purchase_idempotency_A")
    checkout = session(order, "a")
    assert svc.orders.handle("evt_foreign", "checkout.session.completed", checkout, True) == "review"
    assert svc.orders.handle("evt_amount", "checkout.session.completed", checkout | {"amount_total": 100}, False) == "review"
    assert svc.orders.find(user["id"], order["order_no"])["status"] == "creating"
    assert not svc.db.get_user(user["id"])["is_vip"]
    assert svc.orders.handle("evt_paid", "checkout.session.completed", checkout, False) == "processed"
    refund = {
        "object": "charge", "payment_intent": checkout["payment_intent"],
        "refunded": True, "amount_refunded": order["amount"], "currency": order["currency"],
        "metadata": checkout["metadata"],
    }
    assert svc.orders.handle("evt_part", "charge.refunded", refund | {"amount_refunded": 1, "refunded": False}, False) == "review"
    assert svc.orders.handle("evt_dispute", "charge.dispute.created", refund, False) == "review"
    assert svc.db.get_user(user["id"])["is_vip"]
    for event in ("evt_refund", "evt_refund", "evt_refund2"):
        assert svc.orders.handle(event, "charge.refunded", refund, False) == "processed"
    assert svc.orders.find(user["id"], order["order_no"])["status"] == "refunded"
    assert not svc.db.get_user(user["id"])["is_vip"]
    with svc.db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM entitlement_adjustments").fetchone()[0] == 1


def test_checkout_url_is_restricted_to_trusted_stripe_host():
    assert valid_checkout_url("https://checkout.stripe.com/c/pay/cs_test_a")
    assert valid_checkout_url("https://checkout.stripe.com/pay/cs_test_a")
    for bad in ("http://checkout.stripe.com/c/pay/a", "https://checkout.stripe.com.evil.com/c/pay/a",
                "https://user@checkout.stripe.com/c/pay/a", "https://checkout.stripe.com/secret"):
        assert not valid_checkout_url(bad)


def test_order_retry_window_is_twenty_hours():
    fresh = {"created_at": (utcnow() - timedelta(hours=1)).isoformat()}
    stale = {"created_at": (utcnow() - timedelta(hours=21)).isoformat()}
    assert Orders.may_retry_creation(fresh)
    assert not Orders.may_retry_creation(stale)


def test_order_and_session_id_validators_reject_malformed_values():
    assert _our_order("SA12345678901234567890")
    assert _our_order("sa12345678901234567890")
    assert not _our_order("SA123")
    assert not _our_order("SAg12345678901234567890")
    assert _string_id("cs_test_123", "cs_")
    assert not _string_id("cs_", "cs_")
    assert not _string_id("CS_test", "cs_")
    assert _string_id("pi_abc", "pi_")


def test_webhook_verifies_raw_body_and_order_visibility(payment_settings):
    app = create_app(payment_settings)
    try:
        client = app.test_client()
        svc = app.extensions["services"]
        user = svc.db.register_user("owner@example.test", "not-used")
        other = svc.db.register_user("other@example.test", "not-used")
        order = svc.orders.new(user["id"], "purchase_idempotency_A")
        checkout = session(order, "a")
        event = {
            "object": "event", "id": "evt_fixture", "type": "checkout.session.completed",
            "livemode": False, "data": {"object": checkout},
        }
        raw = json.dumps(event, indent=2).encode()
        now = str(int(time.time()))
        signature = hmac.digest(payment_settings.stripe_webhook_secret.encode(), now.encode() + b"." + raw, "sha256")
        header = {"Stripe-Signature": f"t={now},v1={signature.hex()}"}
        assert client.post("/api/payment/webhook", data=raw, headers={"Stripe-Signature": "invalid"}).status_code == 400
        assert svc.orders.find(user["id"], order["order_no"])["status"] == "creating"
        assert client.post("/api/payment/webhook", data=raw, headers=header).status_code == 200
        assert client.post("/api/payment/webhook", data=raw, headers=header).status_code == 200
        from auth import create_token
        token = create_token(other["id"], payment_settings)[0]
        assert client.get("/api/payment/orders/" + order["order_no"], headers={"Authorization": "Bearer " + token}).status_code == 404
        assert svc.orders.find(user["id"], order["order_no"])["status"] == "paid"
    finally:
        app.extensions["services"].close()


def test_checkout_reuses_order_and_filters_private_fields(app, client, svc, account):
    _, auth = account
    seen = []
    def fake(order, email):
        seen.append(order["order_no"])
        return SimpleNamespace(id="cs_test_a", url="https://checkout.stripe.com/c/pay/cs_test_a",
                               payment_status="unpaid", status="open")
    app.extensions["services"].stripe = SimpleNamespace(checkout=fake)
    headers = auth | {"Idempotency-Key": "purchase_idempotency_A"}
    for _ in range(2):
        res = client.post("/api/payment/create-checkout", headers=headers, json={"plan_type": "monthly"})
        assert res.status_code == 200
        assert res.json["data"]["checkout_url"].startswith("https://checkout.stripe.com/")
    assert len(set(seen)) == 1
    order = client.get("/api/payment/orders?limit=1", headers=auth).json["data"][0]
    assert order["order_no"] == seen[0]
    assert "request_key" not in order and "stripe_payment_intent_id" not in order


def _latest_order_status(svc, user_id):
    with svc.db.connection() as conn:
        row = conn.execute(
            "SELECT status FROM orders WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchone()
    return row["status"]


def test_checkout_configuration_error_terminates_order_instead_of_stalling(app, client, svc, account):
    user, auth = account

    def broken(order, email):
        raise stripe.InvalidRequestError("price missing", None)

    svc.stripe = SimpleNamespace(checkout=broken)
    res = client.post("/api/payment/create-checkout", headers=auth | {"Idempotency-Key": "conf-key-0123456789"},
                      json={"plan_type": "monthly"})
    assert res.status_code == 502
    assert res.json["code"] == "CHECKOUT_CONFIGURATION"
    # 配置类错误应把订单置为终态 creation_failed，而不是卡在 creating 无法对账。
    assert _latest_order_status(svc, user["id"]) == "creation_failed"


def test_checkout_transient_error_keeps_order_retryable(app, client, svc, account):
    user, auth = account

    def broken(order, email):
        raise stripe.APIConnectionError("network down")

    svc.stripe = SimpleNamespace(checkout=broken)
    res = client.post("/api/payment/create-checkout", headers=auth | {"Idempotency-Key": "net-key-0123456789"},
                      json={"plan_type": "monthly"})
    assert res.status_code == 503
    assert res.json["code"] == "CHECKOUT_UNAVAILABLE"
    # 网络类临时错误订单保持 creating，允许以相同请求标识重试。
    assert _latest_order_status(svc, user["id"]) == "creating"


def test_checkout_duplicate_creation_is_busy_and_retryable(app, client, svc, account):
    user, auth = account

    def broken(order, email):
        raise stripe.IdempotencyError("duplicate in flight")

    svc.stripe = SimpleNamespace(checkout=broken)
    res = client.post("/api/payment/create-checkout", headers=auth | {"Idempotency-Key": "dup-key-0123456789"},
                      json={"plan_type": "monthly"})
    assert res.status_code == 503
    assert res.json["code"] == "CHECKOUT_BUSY"
    assert _latest_order_status(svc, user["id"]) == "creating"
