"""Minimal Stripe SDK adapter. Secrets and provider exceptions stay at this boundary."""

import hashlib
import time
from urllib.parse import urlencode, urlsplit

import requests
import stripe

from api_common import ApiError
from payments import CURRENCY, PRICE_CNY


class StripeGateway:
    def __init__(self, settings):
        self.settings = settings

    def _client(self, session):
        return stripe.StripeClient(
            self.settings.stripe_key,
            http_client=stripe.RequestsClient(
                session=session, timeout=(4, 12), proxy=self.settings.egress_proxy,
            ),
            max_network_retries=1,
        ).v1

    def checkout(self, order, email):
        with requests.Session() as session:
            session.trust_env = False
            stripe_api = self._client(session)
            if order["stripe_session_id"]:
                checkout = stripe_api.checkout.sessions.retrieve(order["stripe_session_id"])
            else:
                price = stripe_api.prices.retrieve(self.settings.stripe_price)
                if (not price.active or price.type != "one_time" or price.unit_amount != PRICE_CNY
                        or price.currency != CURRENCY or price.livemode is not self.settings.stripe_live):
                    raise ApiError(503, "PRICE_MISMATCH", "支付套餐配置不匹配，请联系管理员")
                redirect = self.settings.frontend_url
                metadata = {
                    "order_no": order["order_no"], "user_id": str(order["user_id"]), "plan_type": order["plan_type"],
                }
                checkout = stripe_api.checkout.sessions.create({
                    "payment_method_types": ["card"],
                    "line_items": [{"price": self.settings.stripe_price, "quantity": 1}],
                    "mode": "payment",
                    "success_url": redirect + "?" + urlencode({"payment": "success", "order_no": order["order_no"]}),
                    "cancel_url": redirect + "?" + urlencode({"payment": "cancel", "order_no": order["order_no"]}),
                    "client_reference_id": str(order["user_id"]),
                    "customer_email": email,
                    "metadata": metadata, "payment_intent_data": {"metadata": metadata},
                }, options={"idempotency_key": "viddownai-checkout-" + order["order_no"]})
        return checkout

    def verify(self, body, signature):
        event = stripe.Webhook.construct_event(body, signature, self.settings.stripe_webhook_secret, tolerance=300)
        timestamp = next((value.strip()[2:] for value in signature.split(",") if value.strip().startswith("t=")), "")
        if not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 12 or abs(time.time() - int(timestamp)) > 300:
            raise ValueError("signature timestamp out of tolerance")
        return event.to_dict()

    def retrieve(self, session_id):
        with requests.Session() as session:
            session.trust_env = False
            return self._client(session).checkout.sessions.retrieve(session_id)

    @staticmethod
    def reconciliation_id(session):
        parts = (session.id, session.status, session.payment_status, session.payment_intent)
        return "reconcile_" + hashlib.sha256(repr(parts).encode()).hexdigest()


def valid_checkout_url(url):
    try:
        loc = urlsplit(url or "")
        return loc.scheme == "https" and loc.netloc == "checkout.stripe.com" and loc.path.startswith(("/c/pay/", "/pay/"))
    except (TypeError, ValueError):
        return False
