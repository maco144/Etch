"""Enough of Square to buy, renew, fail, cancel and refund a subscription, as its API docs describe it.

Taken from wireband's tests/fake_square.py; refunds added."""
import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import httpx

ENV = {"SQUARE_ENVIRONMENT": "sandbox", "SQUARE_ACCESS_TOKEN": "test-token", "SQUARE_LOCATION_ID": "LOC",
       "SQUARE_PLAN_VARIATION": "VAR_MONTH", "SQUARE_WEBHOOK_KEY": "whk",
       "SQUARE_WEBHOOK_URL": "https://staging.example/v1/billing/square",
       "ETCH_PUBLIC_URL": "https://staging.example", "ETCH_SALES_OPEN": "1"}


def day(n=0):
    return (datetime.now(UTC).date() + timedelta(days=n)).isoformat()


def now():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class FakeSquare(httpx.AsyncBaseTransport):
    def __init__(self):
        self.links, self.orders, self.payments, self.subs, self.invoices = {}, {}, {}, {}, {}
        self.disputes = {}
        self.calls, self.down, self.n = [], False, 0
        self.broken = {}   # order id -> "500", or "null" for a 200 with "order": null
        self.slow = None   # an async callable awaited before each answer, to mix up the timing

    def _id(self, kind):
        self.n += 1
        return f"{kind}_{self.n}"

    async def handle_async_request(self, request):
        path, method = request.url.path, request.method
        body = json.loads(request.content or b"{}")
        self.calls.append((method, path, body))
        if self.slow:
            await self.slow()
        if self.down:
            raise httpx.ConnectError("down")
        assert request.url.host == "connect.squareupsandbox.com" and request.headers["authorization"] == "Bearer test-token"
        status, data = self._answer(method, path.split("/")[2:], body)
        return httpx.Response(status, json=data, request=request)

    def _answer(self, method, parts, body):
        missing = 404, {"errors": [{"code": "NOT_FOUND"}]}
        if parts[0] == "orders" and parts[1] in self.broken:
            return (500, {"errors": [{"code": "INTERNAL_SERVER_ERROR"}]}) if self.broken[parts[1]] == "500" else (200, {"order": None})
        if parts[0] == "online-checkout":
            if method == "POST":
                assert body["idempotency_key"] and body["quick_pay"]["location_id"] == "LOC"
                i, order = self._id("link"), self._id("order")
                self.orders[order] = {"id": order, "state": "OPEN"}
                self.links[i] = {"id": i, "order_id": order, "url": f"https://square.link/u/{i}", "body": body}
                return 200, {"payment_link": {k: v for k, v in self.links[i].items() if k != "body"}}
            return (200, {}) if self.links.pop(parts[2], None) else missing
        if parts == ["subscriptions", "search"]:
            want = body["query"]["filter"]["customer_ids"]
            return 200, {"subscriptions": [s for s in self.subs.values() if s["customer_id"] in want]}
        if parts == ["disputes"]:
            return 200, {"disputes": list(self.disputes.values())}
        kind = {"disputes": (self.disputes, "dispute"), "orders": (self.orders, "order"), "payments": (self.payments, "payment"),
                "subscriptions": (self.subs, "subscription"), "invoices": (self.invoices, "invoice")}[parts[0]]
        thing = kind[0].get(parts[1])
        if not thing:
            return missing
        if method == "POST" and parts[2] == "cancel":
            if thing["status"] != "ACTIVE" or thing.get("canceled_date"):
                return 400, {"errors": [{"code": "BAD_REQUEST"}]}
            thing.update(canceled_date=thing["charged_through_date"], version=thing["version"] + 1)
        if method == "PUT":
            if body["subscription"]["version"] != thing["version"]:
                return 409, {"errors": [{"code": "VERSION_MISMATCH"}]}
            thing.update(body["subscription"], version=thing["version"] + 1)
        return 200, {kind[1]: thing}

    # ── what the buyer and the calendar do ──
    def pay(self, url, customer="CUST", subscribe=True):
        link = self.links[url.rsplit("/", 1)[1]]
        pay = self._id("pay")
        self.payments[pay] = {"id": pay, "status": "COMPLETED", "order_id": link["order_id"], "customer_id": customer,
                              "note": link["body"]["payment_note"], "created_at": now(),
                              "amount_money": link["body"]["quick_pay"]["price_money"]}
        self.orders[link["order_id"]]["tenders"] = [{"id": pay, "payment_id": pay}]
        if subscribe:
            self.subscribe(link, customer)
        return self.payments[pay]

    def subscribe(self, link, customer="CUST"):
        variation = link["body"]["checkout_options"]["subscription_plan_id"]
        sub, inv = self._id("sub"), self._id("inv")
        self.invoices[inv] = {"id": inv, "status": "PAID", "subscription_id": sub, "created_at": now(),
                              "public_url": f"https://squareup.com/pay-invoice/{inv}", "payment_requests": [{"due_date": day()}]}
        self.subs[sub] = {"id": sub, "status": "ACTIVE", "customer_id": customer, "plan_variation_id": variation,
                          "created_at": now(), "charged_through_date": day(30 if variation == "VAR_MONTH" else 365),
                          "invoice_ids": [inv], "version": 1}
        return self.subs[sub]

    def renewal_fails(self, sub, days_ago):
        inv = self._id("inv")
        self.invoices[inv] = {"id": inv, "status": "UNPAID", "subscription_id": sub["id"], "created_at": now(),
                              "public_url": f"https://squareup.com/pay-invoice/{inv}", "payment_requests": [{"due_date": day(-days_ago)}]}
        sub["invoice_ids"].insert(0, inv)
        return self.invoices[inv]


    def refund(self, payment):
        """Refund a payment in full, as the seller does in the Square dashboard."""
        payment["refunded_money"] = dict(payment["amount_money"])
        ref = self._id("ref")
        return {"id": ref, "status": "COMPLETED", "payment_id": payment["id"], "amount_money": payment["amount_money"]}

    def dispute(self, payment):
        """The buyer's bank opens a chargeback on *payment*."""
        i = self._id("dispute")
        self.disputes[i] = {"id": i, "state": "EVIDENCE_REQUIRED", "reason": "NOT_AS_DESCRIBED",
                            "disputed_payment": {"payment_id": payment["id"]}, "amount_money": payment["amount_money"],
                            "due_at": day(7) + "T00:00:00Z"}
        return self.disputes[i]

    def renew(self, sub, paid=True):
        """The next month's invoice, paid (or not); returns it."""
        inv = self._id("inv")
        self.invoices[inv] = {"id": inv, "status": "PAID" if paid else "UNPAID", "subscription_id": sub["id"],
                              "created_at": now(), "payment_requests": [{"due_date": day()}]}
        sub["invoice_ids"].insert(0, inv)
        sub["charged_through_date"] = day(60)
        return self.invoices[inv]


    def renewal_payment(self, sub):
        """A paid renewal of *sub*, with its own order and payment; returns the payment."""
        invoice, order, pay = self.renew(sub), self._id("order"), self._id("pay")
        invoice["order_id"] = order
        self.orders[order] = {"id": order, "state": "COMPLETED", "tenders": [{"id": pay, "payment_id": pay}]}
        self.payments[pay] = {"id": pay, "status": "COMPLETED", "order_id": order, "customer_id": sub["customer_id"],
                              "created_at": now(), "amount_money": {"amount": 1900, "currency": "USD"}}
        return self.payments[pay]


def signed(event):
    body = json.dumps(event).encode()
    mac = hmac.new(b"whk", ENV["SQUARE_WEBHOOK_URL"].encode() + body, hashlib.sha256).digest()
    return {"content": body, "headers": {"x-square-hmacsha256-signature": base64.b64encode(mac).decode()}}


def event(kind, thing):
    return signed({"type": f"{kind}.updated", "event_id": "e", "data": {"object": {kind: thing}}})
