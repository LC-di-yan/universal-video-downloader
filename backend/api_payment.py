import stripe
from flask import Blueprint, jsonify, request

from api_common import ApiError, idempotency_key, json_body, rate_limit, services, text_field
from auth import require_auth
from payments import _our_order, _string_id, present
from stripe_gateway import valid_checkout_url

bp = Blueprint("payment", __name__, url_prefix="/api/payment")
WEBHOOK_LIMIT = 512 * 1024


def gateway():
    svc = services()
    if not svc.stripe:
        raise ApiError(503, "PAYMENT_DISABLED", "支付服务未启用")
    return svc.stripe


@bp.post("/create-checkout")
@require_auth
def create_checkout_session(user):
    stripe_api = gateway()
    rate_limit("checkout", 12, str(user["id"]))
    body = json_body()
    if text_field(body, "plan_type", default="monthly", limit=24) != "monthly":
        raise ApiError(400, "INVALID_PLAN", "无效的套餐类型")
    key = idempotency_key()
    if not key:
        raise ApiError(400, "REQUEST_ID_REQUIRED", "创建订单需要 Idempotency-Key")
    orders = services().orders
    order = orders.new(user["id"], key)
    if order["status"] not in {"creating", "pending"}:
        return jsonify(success=True, data=present(order) | {"checkout_url": None})
    if not order["stripe_session_id"] and not orders.may_retry_creation(order):
        raise ApiError(409, "CHECKOUT_REVIEW", "此订单需要先对账，请勿重复购买")
    try:
        checkout = stripe_api.checkout(order, user["email"])
    except stripe.IdempotencyError:
        raise ApiError(503, "CHECKOUT_BUSY", "订单正在创建，请用相同请求标识重试", retry_after=2) from None
    except stripe.InvalidRequestError:
        orders.creation_failed(order["order_no"])
        raise ApiError(502, "CHECKOUT_CONFIGURATION", "支付渠道配置异常，请联系管理员") from None
    except stripe.StripeError:
        raise ApiError(503, "CHECKOUT_UNAVAILABLE", "支付渠道暂不可用，请用相同请求标识重试") from None
    orders.bind(order["order_no"], checkout.id)
    if checkout.payment_status == "paid":
        # Only the signed webhook or an explicit operator reconciliation fulfills an order.
        url = None
    elif checkout.status != "open":
        url = None
    elif valid_checkout_url(checkout.url):
        url = checkout.url
    else:
        raise ApiError(502, "CHECKOUT_INVALID", "支付渠道返回了无效的会话地址")
    return jsonify(success=True, data=orders.find(user["id"], order["order_no"]) | {
        "checkout_url": url, "session_id": checkout.id,
    })


@bp.post("/webhook")
def stripe_webhook():
    stripe_api = gateway()
    request.max_content_length = WEBHOOK_LIMIT
    body = request.get_data(cache=False)
    signature = request.headers.get("Stripe-Signature", "")
    if not signature or len(signature) > 4096:
        raise ApiError(400, "SIGNATURE_REQUIRED", "缺少有效的支付回调签名")
    try:
        event = stripe_api.verify(body, signature)
        event_id, event_type, live = event["id"], event["type"], event["livemode"]
        if event.get("account") or event.get("context"):
            raise ValueError("connected accounts are not configured")
        obj = event["data"]["object"]
        if not _string_id(event_id, "evt_") or not isinstance(event_type, str) or type(live) is not bool:
            raise ValueError("invalid stripe event")
        if not callable(getattr(obj, "get", None)):
            raise ValueError("invalid stripe object")
    except (stripe.SignatureVerificationError, ValueError, TypeError, KeyError, AttributeError):
        raise ApiError(400, "INVALID_WEBHOOK", "无效的支付回调") from None
    verdict = services().orders.handle(event_id, event_type, obj, live)
    if verdict == "retry":
        raise ApiError(503, "ORDER_SYNC_PENDING", "订单暂未完成同步，请重试")
    return jsonify(received=True)


@bp.get("/orders")
@require_auth
def list_orders(user):
    cursor = request.args.get("cursor")
    try:
        limit = int(request.args.get("limit", "20"))
    except ValueError:
        limit = 0
    if not 1 <= limit <= 100 or (cursor is not None and not _our_order(cursor)):
        raise ApiError(400, "INVALID_PAGINATION", "订单分页标识或数量无效")
    items, next_cursor = services().orders.list(user["id"], cursor, limit)
    return jsonify(success=True, data=items, next_cursor=next_cursor)


@bp.get("/orders/<order_no>")
@require_auth
def order_status(order_no, user):
    if not _our_order(order_no):
        raise ApiError(404, "ORDER_NOT_FOUND", "订单不存在")
    res = jsonify(success=True, data=services().orders.find(user["id"], order_no))
    res.headers["Cache-Control"] = "no-store"
    return res
