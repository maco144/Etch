"""Namespace plans, Assent approval counts, and Square checkout (against a fake Square, never the real one)."""
from __future__ import annotations

import asyncio
import hashlib
import random
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select

from etch import billing, plans
from etch.db import get_session
from etch.models import BillingPayment

from . import test_assent_api
from .fake_square import ENV, FakeSquare, day, event, signed

http = test_assent_api.http  # the fixture: app on an in-memory database

SQUARE_KEYS = (*ENV, "SQUARE_PLAN_MONTH")


@pytest.fixture(autouse=True)
def no_square(monkeypatch):
    for k in SQUARE_KEYS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def square(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    fake = FakeSquare()
    monkeypatch.setattr(billing, "_transport", fake)
    monkeypatch.setattr(billing, "_disputes_done", set())   # the fake's ids start again in every test
    monkeypatch.setattr(billing, "_claims", asyncio.Lock())  # bound to this test's event loop
    return fake


async def _namespace(name="acme"):
    from etch.auth import bootstrap_namespace
    ns_id, key = await bootstrap_namespace(name, namespace_id=f"ns_{name}")
    return ns_id, {"Authorization": f"Bearer {key}"}


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


async def _approve(http, doc, headers=None, finalize=True):
    first = {"document_id": doc, "event_type": "created", "document_hash": _sha(doc), "event_index": 0}
    res = await http.post("/v1/assent/stamp", json=first, headers=headers or {})
    if res.status_code != 200 or not finalize:
        return res
    last = {"document_id": doc, "event_type": "finalized", "document_hash": _sha(doc + "!"),
            "parent_hash": _sha(doc), "event_index": 1}
    return await http.post("/v1/assent/stamp", json=last)   # the finalize may come from anyone, keyless


async def _account(http, headers):
    return (await http.get("/v1/account", headers=headers)).json()


async def _paid_count():
    async with get_session() as session:
        return await session.scalar(select(func.count()).select_from(BillingPayment))


# ── accounts and approval counts ──

def test_plans_are_the_prices_and_allowances_alex_set():
    """Alex, 2026-12-28. A change here is a price change: it needs his word, not just a green test."""
    assert plans.PLANS["free"]["approvals_per_month"] == 10 and plans.PLANS["free"]["price_cents"] is None
    assert plans.PLANS["pro"]["approvals_per_month"] == 500 and plans.PLANS["pro"]["price_cents"] == 1900
    assert billing.CURRENCY == "USD" and plans.PAID_PLAN == "pro" and plans.DEFAULT_PLAN == "free"


async def test_keyed_documents_count_when_finalized_and_anonymous_ones_never(http: httpx.AsyncClient):
    _, headers = await _namespace()
    assert (await _approve(http, "doc_anon")).status_code == 200
    assert (await _approve(http, "doc_keyed", headers)).status_code == 200
    assert (await _approve(http, "doc_open", headers, finalize=False)).status_code == 200
    acct = await _account(http, headers)
    assert (acct["plan"], acct["approvals_this_month"], acct["approvals_per_month"]) == ("free", 1, 10)
    assert acct["billing"] == {"on_sale": False}


async def test_a_bad_key_is_refused_not_treated_as_anonymous(http: httpx.AsyncClient):
    res = await _approve(http, "doc_x", {"Authorization": "Bearer etch_live_sk_nope"})
    assert res.status_code == 401


async def test_a_key_has_its_own_hourly_limit_apart_from_the_ip(http, monkeypatch, tmp_path):
    from etch import assent_api
    from etch import assent_docs_api as docs
    monkeypatch.setattr(docs, "DOC_DIR", tmp_path)
    for limiter, most in ((docs._upload_limiter, 1), (docs._keyed_upload_limiter, 2), (assent_api._limiter, 1),
                          (assent_api._keyed_limiter, 2)):
        limiter.reset()
        monkeypatch.setattr(limiter, "_max", most)
    (_, ours), (_, theirs) = await _namespace("ours"), await _namespace("theirs")

    async def upload(headers=None):
        return (await http.post("/v1/assent/document", content=b"x", headers=headers or {})).status_code
    assert [await upload(), await upload()] == [200, 429], "the IP's own"
    assert [await upload(ours) for _ in range(3)] == [200, 200, 429]
    assert await upload(theirs) == 200, "one namespace cannot use up another's"
    assert await upload({"Authorization": "Bearer etch_live_sk_nope"}) == 401, "a bad key is no way past the IP's"

    async def start(doc, headers=None):
        return (await _approve(http, doc, headers, finalize=False)).status_code
    assert [await start("anon1"), await start("anon2")] == [200, 429]
    assert [await start(f"ours{i}", ours) for i in range(3)] == [200, 200, 429]
    assert await start("theirs1", theirs) == 200
    for limiter in (docs._upload_limiter, docs._keyed_upload_limiter, assent_api._limiter, assent_api._keyed_limiter):
        limiter.reset()


async def test_no_approvals_left_refuses_a_new_keyed_document_but_not_anonymous_or_verification(http):
    ns, headers = await _namespace()
    await plans.set_allowance(ns, 1)
    assert (await _approve(http, "doc_1", headers)).status_code == 200
    assert (await _approve(http, "doc_2", headers)).status_code == 402
    assert (await _approve(http, "doc_3")).status_code == 200
    assert (await http.get(f"/v1/assent/verify?hash={_sha('doc_1!')}")).status_code == 200
    assert (await http.get("/v1/assent/chain/doc_1")).json()["chain_intact"] is True
    await plans.set_plan(ns, "pro")
    await plans.set_allowance(ns, None)
    assert (await _account(http, headers))["approvals_per_month"] == plans.PLANS["pro"]["approvals_per_month"]


async def test_no_api_takes_a_plan_from_the_customer(http: httpx.AsyncClient):
    _, headers = await _namespace()
    for method in ("POST", "PUT", "PATCH"):
        res = await http.request(method, "/v1/account", headers=headers, json={"plan": "pro"})
        assert res.status_code == 405
    assert (await _account(http, headers))["plan"] == "free"


# ── Square switched off ──

async def test_everything_off_without_square_settings(http: httpx.AsyncClient, monkeypatch):
    monkeypatch.setenv("ETCH_SALES_OPEN", "1")    # the sales switch alone opens nothing
    _, headers = await _namespace()
    assert billing.settings() is None
    assert (await _account(http, headers))["billing"] == {"on_sale": False}
    assert (await http.post("/v1/account/checkout", headers=headers)).status_code == 404
    assert (await http.post("/v1/account/cancel", headers=headers)).status_code == 404
    assert (await http.post("/v1/billing/square", **signed({"type": "payment.updated"}))).status_code == 404


def test_half_a_setup_or_sandbox_on_the_public_site_is_off(square, monkeypatch):
    assert billing.settings() is not None
    monkeypatch.delenv("SQUARE_ENVIRONMENT")
    assert billing.settings() is None
    monkeypatch.setenv("SQUARE_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("ETCH_PUBLIC_URL", "https://etch.locker")
    assert billing.settings() is None
    monkeypatch.setenv("SQUARE_ENVIRONMENT", "production")
    assert billing.settings() is not None


# ── Square switched on (fake) ──

async def _buy(http, square, headers):
    res = await http.post("/v1/account/checkout", headers=headers)
    assert res.status_code == 200
    payment = square.pay(res.json()["url"])
    assert (await http.post("/v1/billing/square", **event("payment", payment))).status_code == 200
    return payment


async def test_buying_turns_the_plan_on(http: httpx.AsyncClient, square):
    _, headers = await _namespace()
    acct = await _account(http, headers)
    assert acct["billing"]["price"]["amount_cents"] == plans.PLANS["pro"]["price_cents"]
    assert "Rising Sun" in acct["billing"]["statement_note"]
    res = await http.post("/v1/account/checkout", headers=headers)
    assert "Rising Sun" in res.json()["statement_note"]
    sent = square.calls[-1][2]
    assert sent["payment_note"] == "Etch account ns_acme"
    assert sent["quick_pay"]["price_money"] == {"amount": plans.PLANS["pro"]["price_cents"], "currency": "USD"}
    assert (await _account(http, headers))["plan"] == "free"           # opened, not paid
    square.pay(res.json()["url"])
    await billing.sweep()                                              # no webhook: the sweep finds it
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("pro", "active")
    assert (await http.post("/v1/account/checkout", headers=headers)).status_code == 409


async def test_signature_is_checked(http: httpx.AsyncClient, square):
    _, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    good = event("payment", square.pay(url))
    assert (await http.post("/v1/billing/square", content=good["content"])).status_code == 403
    assert (await http.post("/v1/billing/square", content=good["content"] + b" ", headers=good["headers"])).status_code == 403
    assert (await _account(http, headers))["plan"] == "free"


async def test_a_repeated_event_counts_the_payment_once(http: httpx.AsyncClient, square):
    _, headers = await _namespace()
    payment = await _buy(http, square, headers)
    for _ in range(3):
        assert (await http.post("/v1/billing/square", **event("payment", payment))).status_code == 200
    assert await _paid_count() == 1
    assert (await _account(http, headers))["plan"] == "pro"


async def test_another_products_events_are_ignored_without_error(http: httpx.AsyncClient, square):
    _, headers = await _namespace()
    await http.post("/v1/account/checkout", headers=headers)
    theirs = {"id": "pay_d", "status": "COMPLETED", "order_id": "order_dicta", "note": "Dicta account u_1",
              "customer_id": "OTHER", "amount_money": {"amount": 500, "currency": "USD"}}
    square.payments["pay_d"] = theirs
    for kind, thing in (("payment", theirs), ("subscription", {"id": "sub_d", "customer_id": "OTHER"}),
                        ("invoice", {"id": "inv_d", "subscription_id": "sub_d"}),
                        ("refund", {"id": "ref_d", "payment_id": "pay_d"}),
                        ("refund", {"id": "ref_e", "payment_id": "pay_unknown_to_square"})):
        assert (await http.post("/v1/billing/square", **event(kind, thing))).status_code == 200
    assert (await _account(http, headers))["plan"] == "free"
    assert await _paid_count() == 0


async def test_a_refund_takes_the_plan_back(http: httpx.AsyncClient, square):
    _, headers = await _namespace()
    payment = await _buy(http, square, headers)
    refund = square.refund(payment)
    assert (await http.post("/v1/billing/square", **event("refund", refund))).status_code == 200
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("free", "refunded")
    assert all(s.get("canceled_date") for s in square.subs.values())   # and it won't renew
    assert (await http.post("/v1/billing/square", **event("refund", refund))).status_code == 200
    assert (await _account(http, headers))["plan"] == "free"


async def test_a_refunded_renewal_takes_the_plan_back(http: httpx.AsyncClient, square):
    _, headers = await _namespace()
    await _buy(http, square, headers)
    sub = next(iter(square.subs.values()))
    square.renew(sub)["status"] = "REFUNDED"
    assert (await http.post("/v1/billing/square", **event("subscription", sub))).status_code == 200
    assert (await _account(http, headers))["plan"] == "free"


async def test_a_failed_renewal_keeps_the_plan_for_the_grace_period_then_ends_it(http: httpx.AsyncClient, square):
    _, headers = await _namespace()
    await _buy(http, square, headers)
    sub = next(iter(square.subs.values()))
    square.renewal_fails(sub, days_ago=3)
    await billing.sweep()
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("pro", "past_due")
    assert acct["billing"]["pay_url"].startswith("https://")
    square.invoices[sub["invoice_ids"][0]]["payment_requests"] = [{"due_date": "2000-01-01"}]
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "free"
    assert sub["canceled_date"]


async def test_cancel_keeps_what_was_paid_for(http: httpx.AsyncClient, square):
    _, headers = await _namespace()
    await _buy(http, square, headers)
    res = await http.post("/v1/account/cancel", headers=headers)
    assert res.json()["state"] == "ending"
    assert (await _account(http, headers))["plan"] == "pro"


async def test_closed_sales_still_follow_existing_customers(http: httpx.AsyncClient, square, monkeypatch):
    _, headers = await _namespace()
    payment = await _buy(http, square, headers)
    monkeypatch.delenv("ETCH_SALES_OPEN")
    acct = await _account(http, headers)
    assert acct["billing"]["on_sale"] is False and "price" not in acct["billing"]
    _, other = await _namespace("other")
    assert (await http.post("/v1/account/checkout", headers=other)).status_code == 404
    assert (await http.post("/v1/billing/square", **event("refund", square.refund(payment)))).status_code == 200
    assert (await _account(http, headers))["plan"] == "free"


async def test_an_operator_plan_survives_a_sync(http: httpx.AsyncClient, square):
    ns, headers = await _namespace()
    await _buy(http, square, headers)
    await plans.set_allowance(ns, 9999)
    await billing.sweep()
    assert (await _account(http, headers))["approvals_per_month"] == 9999


async def test_unfinished_documents_hold_the_allowance(http: httpx.AsyncClient):
    ns, headers = await _namespace()
    await plans.set_allowance(ns, 2)
    assert (await _approve(http, "doc_a", headers, finalize=False)).status_code == 200
    assert (await _approve(http, "doc_b", headers, finalize=False)).status_code == 200
    assert (await _approve(http, "doc_c", headers, finalize=False)).status_code == 402
    assert (await _account(http, headers))["approvals_this_month"] == 0


async def test_a_refused_document_is_not_left_claimed(http: httpx.AsyncClient):
    _, headers = await _namespace()
    assert (await _approve(http, "doc_taken", finalize=False)).status_code == 200     # anonymous first
    assert (await _approve(http, "doc_taken", headers)).status_code == 409
    from etch.models import AssentDocument
    async with get_session() as session:
        assert await session.scalar(select(func.count()).select_from(AssentDocument)) == 0


async def test_a_non_etch_authorization_header_stays_anonymous(http: httpx.AsyncClient):
    assert (await _approve(http, "doc_basic", {"Authorization": "Basic dXNlcjpwYXNz"})).status_code == 200


async def test_closing_a_link_that_was_just_paid_keeps_it(http: httpx.AsyncClient, square):
    ns, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    record = await billing._get(ns)
    square.pay(url)
    assert (await billing._close_link(ns, record))["pending"] == record["pending"]


async def test_closing_a_link_already_gone_is_not_an_error(http: httpx.AsyncClient, square):
    ns, headers = await _namespace()
    await http.post("/v1/account/checkout", headers=headers)
    record = await billing._get(ns)
    square.links.clear()
    assert "pending" not in await billing._close_link(ns, record)


async def test_a_paid_checkout_gives_the_plan_without_a_note(http: httpx.AsyncClient, square):
    _, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    payment = square.pay(url)
    del payment["note"]                        # Square may leave payment_note off a subscription checkout
    assert (await http.post("/v1/billing/square", **event("payment", payment))).status_code == 200
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("pro", "active")


async def test_our_note_on_another_order_gives_nothing(http: httpx.AsyncClient, square):
    ns, headers = await _namespace()
    await http.post("/v1/account/checkout", headers=headers)
    stray = {"id": "pay_x", "status": "COMPLETED", "order_id": "order_elsewhere", "note": "Etch account ns_acme",
             "customer_id": "CUST", "created_at": "2026-12-28T00:00:00Z",
             "amount_money": {"amount": 500, "currency": "USD"}}
    square.payments["pay_x"] = stray
    assert (await http.post("/v1/billing/square", **event("payment", stray))).status_code == 200
    await billing.sync(ns, "pay_x")            # even when asked about it directly
    assert (await _account(http, headers))["plan"] == "free"
    assert await _paid_count() == 0


async def test_closing_sales_closes_open_checkout_pages_at_the_next_sweep(http: httpx.AsyncClient, square, monkeypatch):
    ns, headers = await _namespace()
    _, other = await _namespace("other")
    await http.post("/v1/account/checkout", headers=headers)
    paid_url = (await http.post("/v1/account/checkout", headers=other)).json()["url"]
    square.pay(paid_url)                       # paid just before sales closed, no webhook yet
    monkeypatch.delenv("ETCH_SALES_OPEN")
    await billing.sweep()
    assert "pending" not in await billing._get(ns)
    assert not [x for x in square.links.values() if x["url"] != paid_url]   # the unpaid page is gone at Square
    assert (await _account(http, headers))["plan"] == "free"
    assert (await _account(http, other))["plan"] == "pro"                    # the payment is still followed


async def test_open_sales_keep_a_fresh_checkout_page(http: httpx.AsyncClient, square):
    ns, headers = await _namespace()
    await http.post("/v1/account/checkout", headers=headers)
    await billing.sweep()
    assert (await billing._get(ns))["pending"]
    assert len(square.links) == 1


async def test_closing_sales_follows_a_payment_made_while_the_page_closes(http: httpx.AsyncClient, square, monkeypatch):
    _, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    answer = square._answer

    def paid_as_it_closes(method, parts, body):
        if method == "DELETE":
            square.pay(url)                    # after the sweep's first look, before the page is gone
        return answer(method, parts, body)

    monkeypatch.setattr(square, "_answer", paid_as_it_closes)
    monkeypatch.delenv("ETCH_SALES_OPEN")
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"


async def test_closing_sales_keeps_a_page_whose_payment_is_still_going_through(http, square, monkeypatch):
    ns, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    payment = square.pay(url)
    payment["status"] = "APPROVED"
    monkeypatch.delenv("ETCH_SALES_OPEN")
    await billing.sweep()
    assert (await billing._get(ns))["pending"]                    # still followed
    payment["status"] = "COMPLETED"
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"



# ── before sales open: lost subscriptions, chargebacks, price checks ──

async def _alarms(caplog) -> list[str]:
    """The alarms saved for `etch-billing alarms` to send, which are also the ones logged."""
    saved = [a.message for a in await billing.unsent_alarms()]
    assert [f"Billing ALARM: {m}" for m in saved] == [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Billing ALARM")]
    return saved


async def _age(ns: str, **seconds_ago: float) -> None:
    record = await billing._get(ns)
    record.update({k: v - s for k, s in seconds_ago.items() for v in [record[k]]})
    await billing._save(ns, record)


async def test_a_subscription_never_found_is_looked_for_alarmed_and_can_be_cancelled(http, square, caplog):
    ns, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    payment = square.pay(url, subscribe=False)
    await http.post("/v1/billing/square", **event("payment", payment))
    assert (await _account(http, headers))["plan"] == "pro"     # they paid
    await billing.sweep()
    assert not await _alarms(caplog)                                  # Square may just be slow
    await _age(ns, paid_at=3600)
    await billing.sweep()
    await billing.sweep()
    assert len(await _alarms(caplog)) == 1                            # within the hour, once
    res = await http.post("/v1/account/cancel", headers=headers)
    assert res.status_code == 200 and res.json()["state"] == "ending"
    said = await _alarms(caplog)                                      # these go to Alex: namespace and payment only
    assert len(said) == 2 and all(ns in m and payment["id"] in m and payment["customer_id"] not in m for m in said)
    await _age(ns, paid_at=40 * 86400)
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"     # (e) Square may still be charging them
    link = next(iter(square.links.values()))
    sub = square.subscribe(link)                                # found at last, after the 31 days
    await billing.sweep()
    assert sub["canceled_date"]                                 # the customer's cancel is carried out
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"], acct["billing"]["until"]) == ("pro", "ending", sub["canceled_date"])


async def test_an_open_chargeback_raises_an_alarm_and_keeps_the_plan(http, square, caplog):
    _, headers = await _namespace()
    payment = await _buy(http, square, headers)
    dispute = square.dispute(payment)
    assert (await http.post("/v1/billing/square", **event("dispute", dispute))).status_code == 200
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("pro", "active")
    assert not any(s.get("canceled_date") for s in square.subs.values())
    alarms = await _alarms(caplog)
    assert len(alarms) == 1 and dispute["due_at"] in alarms[0]          # with the answer-by date
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"
    assert len(await _alarms(caplog)) == 1


@pytest.mark.parametrize("webhook", [True, False])
@pytest.mark.parametrize("outcome", ["LOST", "ACCEPTED"])
async def test_a_lost_chargeback_ends_the_plan_and_the_subscription(http, square, caplog, outcome, webhook):
    _, headers = await _namespace()
    payment = await _buy(http, square, headers)
    dispute = square.dispute(payment)
    await billing.sweep()                                                # open: an alarm, nothing ends
    dispute["state"] = outcome
    if webhook:
        assert (await http.post("/v1/billing/square", **event("dispute", dispute))).status_code == 200
    else:
        await billing.sweep()                                            # its webhook lost
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("free", "disputed")
    assert all(s.get("canceled_date") for s in square.subs.values())
    assert len(await _alarms(caplog)) == 2
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "free"
    assert len(await _alarms(caplog)) == 2


@pytest.mark.parametrize("outcome", ["WON", "INQUIRY_CLOSED"])
async def test_a_chargeback_won_changes_nothing(http, square, caplog, outcome):
    _, headers = await _namespace()
    dispute = square.dispute(await _buy(http, square, headers))
    dispute["state"] = outcome
    await billing.sweep()
    assert (await http.post("/v1/billing/square", **event("dispute", dispute))).status_code == 200
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("pro", "active")
    assert not any(s.get("canceled_date") for s in square.subs.values())
    assert not await _alarms(caplog)


async def test_a_plan_ended_by_a_chargeback_still_open_comes_back(http, square, caplog):
    ns, headers = await _namespace()
    dispute = square.dispute(await _buy(http, square, headers))
    record = await billing._get(ns)                                      # as an earlier version left it
    record.update(disputed=dispute["id"], state="disputed", alarms=[f"dispute:{dispute['id']}"])
    await billing._save(ns, record)
    await plans.set_plan(ns, "free")
    record["tier"] = "free"
    await billing._save(ns, record)
    sub = next(iter(square.subs.values()))
    sub["canceled_date"] = sub["charged_through_date"]                   # which that version also did
    await billing.sweep()
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"], acct["billing"]["until"]) == ("pro", "ending", sub["canceled_date"])
    assert "disputed" not in await billing._get(ns)
    alarms = await _alarms(caplog)                                             # the answer-by date, and the subscription
    assert len(alarms) == 2 and dispute["due_at"] in alarms[0] and "paid-through" in alarms[1]


@pytest.mark.parametrize("money", [{"amount": 1, "currency": "JPY"}, {"amount": 1900, "currency": "JPY"},
                                   {"amount": 1, "currency": "USD"}])
async def test_a_payment_not_of_our_price_gives_nothing(http, square, caplog, money):
    _, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    payment = square.pay(url)
    payment["amount_money"] = money
    assert (await http.post("/v1/billing/square", **event("payment", payment))).status_code == 200
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "free"
    assert await _paid_count() == 0
    assert len(await _alarms(caplog)) == 2                           # not counted; its subscription cancelled
    assert next(iter(square.subs.values()))["canceled_date"]
    assert (await http.post("/v1/account/checkout", headers=headers)).status_code == 200   # can buy again


async def test_a_refund_is_decided_by_the_newest_paid_period(http, square):
    _, headers = await _namespace()
    payment = await _buy(http, square, headers)
    sub = next(iter(square.subs.values()))
    payment["refunded_money"] = {"amount": 100, "currency": "USD"}       # partial: nothing changes
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"
    renewal = square.renew(sub)
    renewal["created_at"] = (datetime.now(UTC) + timedelta(days=31)).isoformat()
    square.refund(payment)                                               # the first month, in full
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"              # the renewal since is paid
    renewal["status"] = "REFUNDED"
    square.renewal_fails(sub, days_ago=1)                                # newest invoice: not a paid one
    await billing.sweep()
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("free", "refunded")


@pytest.mark.parametrize("url", ["https://etch.locker.", "https://etch.locker@x.example", "https://ETCH.LOCKER:443/x",
                                 "https://www.assent.to", "etch.locker", "https://etch。locker",
                                 "https://x.example\\@etch.locker", "https://[etch.locker"])
def test_sandbox_is_refused_on_every_public_address(square, monkeypatch, url):
    assert billing.settings() is not None
    for setting in ("ETCH_PUBLIC_URL", "SQUARE_WEBHOOK_URL"):
        with monkeypatch.context() as m:
            m.setenv(setting, url)
            assert billing.settings() is None, setting


async def test_a_chargeback_ends_only_what_the_disputed_payment_paid_for(http, square, caplog):
    _, headers = await _namespace()
    _, other = await _namespace("other")
    await _buy(http, square, headers)
    await _buy(http, square, other)                              # same customer pays for both
    elsewhere = {"id": "pay_d", "status": "COMPLETED", "order_id": "order_dicta", "customer_id": "CUST",
                 "amount_money": {"amount": 500, "currency": "USD"}}
    square.payments["pay_d"] = elsewhere                         # and for another product
    elsewhere_dispute = square.dispute(elsewhere)
    renewal = square.renew(next(iter(square.subs.values())))     # the first namespace's renewal
    renewal["order_id"] = "order_renewal"
    square.payments["pay_r"] = {"id": "pay_r", "status": "COMPLETED", "order_id": "order_renewal",
                                 "customer_id": "CUST", "amount_money": {"amount": 1900, "currency": "USD"}}
    won = square.dispute(square.payments["pay_r"])
    won["state"] = "WON"
    await billing.sweep()
    assert [(await _account(http, h))["plan"] for h in (headers, other)] == ["pro", "pro"]
    won["state"] = "EVIDENCE_REQUIRED"
    billing._disputes_done.clear()                               # as after a restart
    await billing.sweep()
    assert [(await _account(http, h))["plan"] for h in (headers, other)] == ["pro", "pro"]
    won["state"] = elsewhere_dispute["state"] = "LOST"
    await billing.sweep()
    assert [(await _account(http, h))["plan"] for h in (headers, other)] == ["free", "pro"]


@pytest.mark.parametrize("lost_first", [True, False])
async def test_an_old_chargeback_never_ends_a_new_purchase(http, square, caplog, lost_first):
    _, headers = await _namespace()
    dispute = square.dispute(await _buy(http, square, headers))
    if lost_first:
        dispute["state"] = "LOST"
        await billing.sweep()
        assert (await _account(http, headers))["plan"] == "free"
    next(iter(square.subs.values()))["status"] = "CANCELED"     # the first purchase is over
    await _buy(http, square, headers)
    dispute["state"] = "LOST"                                    # lost only after the new purchase
    billing._disputes_done.clear()                               # as after a restart
    await billing.sweep()
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("pro", "active")
    assert not (await billing._get("ns_acme")).get("disputed")


async def test_a_chargeback_on_an_earlier_subscriptions_renewal_raises_an_alarm_only(http, square, caplog):
    ns, headers = await _namespace()
    await _buy(http, square, headers)
    first = next(iter(square.subs.values()))
    renewal = square.renew(first)                                # the first purchase renewed once
    renewal["order_id"] = "order_renewal"
    square.payments["pay_r"] = {"id": "pay_r", "status": "COMPLETED", "order_id": "order_renewal",
                                 "customer_id": "CUST", "amount_money": {"amount": 1900, "currency": "USD"}}
    first["status"] = "CANCELED"                                 # then ended
    await _buy(http, square, headers)                            # and the customer bought again
    record = await billing._get(ns)
    record["strays"] = [{"payment_id": "pay_s", "customer_id": "CUST", "asked_at": 0, "paid_at": 0,
                         "subscription_id": "sub_gone"}]           # one Square no longer knows
    await billing._save(ns, record)
    assert (await billing._get(ns))["subscription_id"] != first["id"]
    dispute = square.dispute(square.payments["pay_r"])
    dispute["state"] = "LOST"
    await billing.sweep()
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("pro", "active")   # the plan now is left alone
    assert not any(s.get("canceled_date") for s in square.subs.values() if s["id"] != first["id"])
    assert not (await billing._get(ns)).get("disputed")
    alarms = await _alarms(caplog)
    assert len(alarms) == 1 and dispute["id"] in alarms[0] and "earlier purchase" in alarms[0]


# ── finding a lost subscription ──

# Card 1326: a found subscription is attached or cancelled only when exactly one purchase could own it. Otherwise
# nothing changes at Square, the plans stay on, and one alarm names the subscription and every candidate.

def _cancels(square) -> list:
    return [c for c in square.calls if c[0] in ("POST", "PUT") and c[1].startswith("/v2/subscriptions/")
            and not c[1].endswith("/search")]


def _link(square, url):
    return square.links[url.rsplit("/", 1)[1]]


async def _returning(http, square, headers):
    """A namespace that bought before; that subscription has ended."""
    await _buy(http, square, headers)
    old = next(iter(square.subs.values()))
    old.update(status="CANCELED", canceled_date=day(-30))
    _ago(old, 60)
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "free"
    return old


@pytest.mark.parametrize("webhook", [True, False])
@pytest.mark.parametrize("b_returning", [False, True])
@pytest.mark.parametrize("b", ["placed", "not placed", "order shows no payment"])   # the last is case (c)
async def test_a_cancelled_lost_subscription_and_a_newer_one_of_the_same_customer_are_never_guessed(
        http, square, caplog, b, b_returning, webhook):
    """Case (a): A cancelled with its subscription missing, B of the same Square customer pays, A synced first."""
    a, ha = await _namespace()
    nb, hb = await _namespace("other")
    old = await _returning(http, square, hb) if b_returning else None
    url = (await http.post("/v1/account/checkout", headers=ha)).json()["url"]
    await http.post("/v1/billing/square", **event("payment", square.pay(url, subscribe=False)))
    assert (await http.post("/v1/account/cancel", headers=ha)).json()["state"] == "ending"
    await _age(a, asked_at=3600, paid_at=3600)                   # A's subscription is still missing
    url = (await http.post("/v1/account/checkout", headers=hb)).json()["url"]
    payment = square.pay(url, subscribe=False)                   # the same customer pays for B
    if b == "placed":
        await http.post("/v1/billing/square", **event("payment", payment))
    if b == "order shows no payment":
        del square.orders[_link(square, url)["order_id"]]["tenders"]
    sub_b = square.subscribe(_link(square, url))
    square.calls.clear()
    for n in range(2):
        if n and b == "order shows no payment":
            assert not [m for m in await _alarms(caplog) if sub_b["id"] in m]   # B's page may yet show it paid
            _ago(sub_b, (billing.FIND_SECONDS + 1) / 86400)
            record = await billing._get(nb)
            record["pending"]["asked_at"] -= billing.FIND_SECONDS + 30
            await billing._save(nb, record)
        if webhook:                                              # A's record comes first in either
            assert (await http.post("/v1/billing/square", **event("subscription", sub_b))).status_code == 200
        else:
            await billing.sweep()
    assert not _cancels(square) and not sub_b.get("canceled_date")
    assert (await billing._get(a)).get("subscription_id") is None
    assert (await billing._get(nb)).get("subscription_id") in (None, old and old["id"])
    assert (await _account(http, ha))["plan"] == "pro"
    said = [m for m in await _alarms(caplog) if sub_b["id"] in m]
    assert len(said) == 1 and a in said[0] and nb in said[0] and payment["customer_id"] not in said[0]
    if b == "order shows no payment":
        assert "no payment seen" in said[0]
    else:
        await billing.sweep()
        assert (await _account(http, hb))["plan"] == "pro"
        await billing.attach(nb, sub_b["id"])                    # the operator decides
        assert (await billing._get(nb))["subscription_id"] == sub_b["id"]
        await billing.sweep()
        assert (await billing._get(a)).get("subscription_id") is None and not sub_b.get("canceled_date")
        assert (await _account(http, ha))["plan"] == (await _account(http, hb))["plan"] == "pro"


@pytest.mark.parametrize("webhook", [True, False])
async def test_a_late_subscription_and_a_cancelled_one_of_the_same_customer_are_never_guessed(
        http, square, caplog, webhook):
    """Case (b), and (e): A pays, its subscription late; B pays and cancels; A's turns up; both keep charging."""
    a, ha = await _namespace()
    nb, hb = await _namespace("other")
    url_a = (await http.post("/v1/account/checkout", headers=ha)).json()["url"]
    await http.post("/v1/billing/square", **event("payment", square.pay(url_a, subscribe=False)))
    await _buy(http, square, hb)
    sub_b = next(iter(square.subs.values()))
    assert (await http.post("/v1/account/cancel", headers=hb)).json()["state"] == "ending"
    sub_a = square.subscribe(_link(square, url_a))
    if webhook:
        await http.post("/v1/billing/square", **event("subscription", sub_a))
    await billing.sweep()
    assert not _cancels(square)
    assert not (await billing._get(a)).get("subscription_id") and not (await billing._get(nb)).get("subscription_id")
    for sub in (sub_a, sub_b):
        said = [m for m in await _alarms(caplog) if sub["id"] in m and "could belong" in m]
        assert len(said) == 1 and a in said[0] and nb in said[0]
    for ns in (a, nb):
        await _age(ns, asked_at=40 * 86400, paid_at=40 * 86400)
    square.renew(sub_a)
    square.renew(sub_b)                                          # Square keeps charging both
    await billing.sweep()
    assert (await _account(http, ha))["plan"] == (await _account(http, hb))["plan"] == "pro"
    assert (await _account(http, hb))["billing"]["state"] == "ending"
    assert not _cancels(square)


@pytest.mark.parametrize("webhook", [True, False])
@pytest.mark.parametrize("outcome", ["LOST", "ACCEPTED"])
async def test_a_chargeback_on_a_payment_whose_subscription_is_not_found(http, square, caplog, outcome, webhook):
    """Case (f): an alarm while open; lost or accepted, the plan ends, and nothing at Square is guessed."""
    _, ha = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=ha)).json()["url"]
    payment = square.pay(url, subscribe=False)
    await http.post("/v1/billing/square", **event("payment", payment))
    dispute = square.dispute(payment)
    if webhook:
        await http.post("/v1/billing/square", **event("dispute", dispute))
    else:
        await billing.sweep()
    assert (await _account(http, ha))["plan"] == "pro"
    assert any(dispute["id"] in m for m in await _alarms(caplog))
    dispute["state"] = outcome
    if webhook:
        assert (await http.post("/v1/billing/square", **event("dispute", dispute))).status_code == 200
    else:
        await billing.sweep()
    acct = await _account(http, ha)
    assert (acct["plan"], acct["billing"]["state"]) == ("free", "disputed")
    said = [m for m in await _alarms(caplog) if dispute["id"] in m]
    assert len(said) == 2 and "isn't found, cancel it in Square" in said[1]
    assert not _cancels(square)
    sub = square.subscribe(_link(square, url))                   # found later, and only this purchase's
    await billing.sweep()
    assert sub["canceled_date"] and (await _account(http, ha))["plan"] == "free"


@pytest.mark.parametrize("webhook", [True, False])
@pytest.mark.parametrize("broken", ["500", "null"])
async def test_an_order_square_cannot_answer_holds_up_no_one_else(http, square, caplog, broken, webhook):
    """Case (g): another namespace's checkout order answers 500, or 200 with "order": null, at every read."""
    y, hy = await _namespace()
    _, hz = await _namespace("third")
    x, hx = await _namespace("other")
    await _buy(http, square, hz)
    sub_z = next(iter(square.subs.values()))
    url_y = (await http.post("/v1/account/checkout", headers=hy)).json()["url"]
    payment = square.pay(url_y, customer="CUST_Y")
    sub_y = next(s for s in square.subs.values() if s["customer_id"] == "CUST_Y")
    (await http.post("/v1/account/checkout", headers=hx)).json()
    record = await billing._get(x)
    record["pending"]["asked_at"] += 120                         # opened after Y's subscription started
    await billing._save(x, record)
    square.broken[record["pending"]["order_id"]] = broken
    square.renewal_fails(sub_z, days_ago=billing.GRACE_DAYS + 1)
    if webhook:
        assert (await http.post("/v1/billing/square", **event("payment", payment))).status_code == 200
        assert (await http.post("/v1/billing/square", **event("subscription", sub_z))).status_code == 200
    else:
        await billing.sweep()
    assert (await billing._get(y))["subscription_id"] == sub_y["id"]
    assert (await _account(http, hy))["plan"] == "pro" and (await _account(http, hz))["plan"] == "free"
    assert (await _account(http, hx))["plan"] == "free" and (await billing._get(x))["pending"]


async def test_an_unreadable_order_that_could_own_a_subscription_keeps_it_unattached(http, square, caplog):
    y, hy = await _namespace()
    x, hx = await _namespace("other")
    (await http.post("/v1/account/checkout", headers=hx)).json()
    square.broken[(await billing._get(x))["pending"]["order_id"]] = "500"
    await _buy(http, square, hy)
    sub = next(iter(square.subs.values()))
    assert (await _account(http, hy))["plan"] == "pro" and not (await billing._get(y)).get("subscription_id")
    said = [m for m in await _alarms(caplog) if sub["id"] in m]
    assert len(said) == 1 and f"{x} checkout" in said[0] and "order unreadable" in said[0]   # alarmed at once


async def test_a_payment_without_a_customer_holds_up_no_ones_subscription(http, square):
    _, hx = await _namespace("other")
    url = (await http.post("/v1/account/checkout", headers=hx)).json()["url"]
    await http.post("/v1/billing/square", **event("payment", square.pay(url, customer=None, subscribe=False)))
    y, hy = await _namespace()
    await _buy(http, square, hy)
    assert (await billing._get(y))["subscription_id"] == next(iter(square.subs))


async def test_two_syncs_at_once_never_give_one_subscription_to_two_accounts(http, square):
    """Case (d): webhook syncs and a sweep at once, Square's answers slow in a few hundred random orders."""
    from sqlalchemy import delete

    from etch.models import BillingAccount, BillingAlarm
    a, _ = await _namespace()
    nb, _ = await _namespace("other")
    rng = random.Random(1326)

    async def slow():
        for _ in range(rng.randrange(4)):
            await asyncio.sleep(0)
    for _ in range(300):
        async with get_session() as session:
            for table in (BillingAccount, BillingPayment, BillingAlarm):
                await session.execute(delete(table))
        square.__init__()
        customers = rng.choice([("C1", "C1"), ("C1", "C2")])
        payments = []
        for ns, customer in zip((a, nb), customers):
            payments.append(square.pay(await billing.checkout(ns), customer=customer, subscribe=rng.random() < 0.8))
        square.slow = slow
        jobs = [billing.sync(a, payments[0]["id"]), billing.sync(nb, payments[1]["id"]), billing.sweep(),
                *[billing.handle_event({"data": {"object": {"subscription": s}}}) for s in square.subs.values()]]
        rng.shuffle(jobs)
        await asyncio.gather(*jobs)
        square.slow = None
        held = [p["subscription_id"] for r in (await billing._load()).values() for p in billing._purchases(r)
                if p.get("subscription_id")]
        assert len(held) == len(set(held)), (customers, held)
        if customers[0] != customers[1]:
            await billing.sweep()
            for ns, p in zip((a, nb), payments):
                mine = [s["id"] for s in square.subs.values() if s["customer_id"] == p["customer_id"]]
                assert (await billing._get(ns)).get("subscription_id") == (mine[0] if mine else None)



async def test_two_subscriptions_one_purchase_could_own_are_never_guessed_between(http, square, caplog):
    a, ha = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=ha)).json()["url"]
    square.pay(url, subscribe=False)
    link = square.links[url.rsplit("/", 1)[1]]
    mine, later = square.subscribe(link), square.subscribe(link)
    later["created_at"] = (datetime.now(UTC) + timedelta(hours=2)).isoformat()   # no longer: "the closest"
    await billing.sweep()
    assert not (await billing._get(a)).get("subscription_id") and (await _account(http, ha))["plan"] == "pro"
    said = await _alarms(caplog)
    assert [len([m for m in said if s["id"] in m]) for s in (mine, later)] == [1, 1]


async def test_a_purchase_saved_while_square_answers_is_still_a_candidate(http, square, caplog):
    """The re-read in the claim's transaction: B buys while A's sync waits on Square, after A last read our records."""
    a, ha = await _namespace()
    nb, _ = await _namespace("other")
    _, hz = await _namespace("third")
    url = (await http.post("/v1/account/checkout", headers=ha)).json()["url"]
    await http.post("/v1/billing/square", **event("payment", square.pay(url, subscribe=False)))
    sub = square.subscribe(_link(square, url))
    url_z = (await http.post("/v1/account/checkout", headers=hz)).json()["url"]
    square.pay(url_z, customer="CUST_Z", subscribe=False)        # another customer's, not placed yet: read by A's sync
    order_z, done = _link(square, url_z)["order_id"], []

    async def b_buys_meanwhile():
        if done or not square.calls[-1][1].endswith(order_z):
            return
        done.append(True)
        square.slow = None
        payment = square.pay(await billing.checkout(nb), subscribe=False)
        await billing.sync(nb, payment["id"])                    # saved before A's claim
    square.slow = b_buys_meanwhile
    await billing.sync(a)
    assert done and (await billing._get(nb))["payment_id"]
    assert not (await billing._get(a)).get("subscription_id") and not (await billing._get(nb)).get("subscription_id")
    said = [m for m in await _alarms(caplog) if sub["id"] in m]
    assert len(said) == 1 and a in said[0] and nb in said[0]


# Review of card 1326: an abandoned page, an order Square can't show, a renewal's chargeback

async def _close_page_of(ns, seconds_ago):
    record = await billing._get(ns)
    record["old_checkouts"][0]["closed_at"] -= seconds_ago
    await billing._save(ns, record)


@pytest.mark.parametrize("webhook", [True, False])
async def test_an_abandoned_checkout_page_closes_within_hours_and_owns_nothing_made_after(http, square, caplog, webhook):
    x, hx = await _namespace("other")
    await http.post("/v1/account/checkout", headers=hx)
    record = await billing._get(x)
    record["pending"]["asked_at"] -= 3601
    await billing._save(x, record)
    await billing.sweep()
    record = await billing._get(x)
    assert not record.get("pending") and not square.links and record["old_checkouts"]   # closed, watched as before
    await _close_page_of(x, 3600)
    y, hy = await _namespace()
    if webhook:
        await _buy(http, square, hy)
    else:
        square.pay((await http.post("/v1/account/checkout", headers=hy)).json()["url"])
        await billing.sweep()
    sub = next(iter(square.subs.values()))
    assert (await billing._get(y))["subscription_id"] == sub["id"]
    assert not [m for m in await _alarms(caplog) if sub["id"] in m]


@pytest.mark.parametrize("broken", ["500", "null"])
async def test_an_unreadable_checkout_page_still_closes(http, square, broken):
    ns, headers = await _namespace()
    await http.post("/v1/account/checkout", headers=headers)
    record = await billing._get(ns)
    square.broken[record["pending"]["order_id"]] = broken
    record["pending"]["asked_at"] -= billing.REUSE_SECONDS + 1
    await billing._save(ns, record)
    await billing.sweep()
    record = await billing._get(ns)
    assert not record.get("pending") and not square.links and record["old_checkouts"]


@pytest.mark.parametrize("broken", ["500", "null"])
async def test_a_customer_whose_own_checkout_order_square_cannot_show_can_still_cancel(http, square, caplog, broken):
    ns, headers = await _namespace()
    old_url, _ = await _two_checkouts(http, square, headers, ns)
    square.pay(old_url)
    await billing.sweep()
    sub = next(iter(square.subs.values()))
    newer = (await billing._get(ns))["old_checkouts"][0]["order_id"]
    square.broken[newer] = broken
    res = await http.post("/v1/account/cancel", headers=headers)
    assert res.status_code == 200 and res.json()["state"] == "ending"
    record = await billing._get(ns)
    record["unread"][newer] -= billing.FIND_SECONDS + 1
    await billing._save(ns, record)
    await billing.sweep()
    assert len([m for m in await _alarms(caplog) if m.startswith(f"{ns}: Square")]) == 1
    assert not sub.get("canceled_date")                          # the unreadable page could still own it
    record = await billing._get(ns)
    record["unread"][newer] -= billing.ASIDE_SECONDS
    await billing._save(ns, record)
    await billing.sweep()
    await billing.sweep()
    said = [m for m in await _alarms(caplog) if m.startswith(f"{ns}: Square")]
    assert len(said) == 2 and newer in said[1] and "set aside" in said[1]
    assert not (await billing._get(ns)).get("old_checkouts")
    assert (await billing._get(ns))["subscription_id"] == sub["id"] and sub["canceled_date"]   # the cancel carried out
    square.renewal_fails(sub, days_ago=billing.GRACE_DAYS + 1)
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "free"     # followed again


async def _lost_subscription(http, square, ha, hx):
    """A pays; its subscription can't be attached while another namespace's unreadable open page could own it."""
    url = (await http.post("/v1/account/checkout", headers=ha)).json()["url"]
    await http.post("/v1/billing/square", **event("payment", square.pay(url, subscribe=False)))
    await http.post("/v1/account/checkout", headers=hx)
    for order in set(square.orders) - {_link(square, url)["order_id"]}:
        square.broken[order] = "500"
    return square.subscribe(_link(square, url))


@pytest.mark.parametrize("webhook", [True, False])
@pytest.mark.parametrize("outcome", ["LOST", "ACCEPTED"])
async def test_a_chargeback_on_a_renewal_whose_subscription_is_not_found(http, square, caplog, outcome, webhook):
    a, ha = await _namespace()
    _, hx = await _namespace("other")
    sub = await _lost_subscription(http, square, ha, hx)
    await billing.sweep()
    assert not (await billing._get(a)).get("subscription_id")
    dispute = square.dispute(square.renewal_payment(sub))

    async def tell():
        if webhook:
            assert (await http.post("/v1/billing/square", **event("dispute", dispute))).status_code == 200
        else:
            await billing.sweep()
    await tell()
    assert (await _account(http, ha))["plan"] == "pro"
    assert len([m for m in await _alarms(caplog) if dispute["id"] in m]) == 1
    dispute["state"] = outcome
    await tell()
    acct = await _account(http, ha)
    assert (acct["plan"], acct["billing"]["state"]) == ("free", "disputed")
    assert (await _account(http, hx))["plan"] == "free" and not _cancels(square)


@pytest.mark.parametrize("webhook", [True, False])
@pytest.mark.parametrize("unsure", ["two purchases miss theirs", "not our plan"])
async def test_a_chargeback_on_a_renewal_no_one_purchase_owns_is_an_alarm_only(http, square, caplog, unsure, webhook):
    a, ha = await _namespace()
    _, hb = await _namespace("other")
    url = (await http.post("/v1/account/checkout", headers=ha)).json()["url"]
    await http.post("/v1/billing/square", **event("payment", square.pay(url, subscribe=False)))
    if unsure == "two purchases miss theirs":
        url_b = (await http.post("/v1/account/checkout", headers=hb)).json()["url"]
        await http.post("/v1/billing/square", **event("payment", square.pay(url_b, subscribe=False)))
        sub = square.subscribe(_link(square, url))
    else:
        sub = square.subscribe(_link(square, url))
        sub["plan_variation_id"] = "VAR_DICTA"                   # another product's, same customer
    dispute = square.dispute(square.renewal_payment(sub))
    for state in ("EVIDENCE_REQUIRED", "LOST"):
        dispute["state"] = state
        if webhook:
            assert (await http.post("/v1/billing/square", **event("dispute", dispute))).status_code == 200
        else:
            await billing.sweep()
    said = [m for m in await _alarms(caplog) if dispute["id"] in m]
    assert len(said) == 2 and all(a in m for m in said) and "LOST" in said[1]
    assert (unsure == "not our plan") == ("doesn't show" in said[1])
    assert [(await _account(http, h))["plan"] for h in (ha, hb)] == ["pro", "pro" if unsure != "not our plan" else "free"]
    assert not _cancels(square)


# ── a payment on an old checkout page ──

async def _two_checkouts(http, square, headers, ns):
    """An old page left open in the buyer's browser, then a newer checkout that closed it."""
    old_url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    old_link = dict(square.links)
    record = await billing._get(ns)
    record["pending"]["asked_at"] -= billing.REUSE_SECONDS + 1
    await billing._save(ns, record)
    new_url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    assert new_url != old_url and old_url.rsplit("/", 1)[1] not in square.links
    square.links.update(old_link)       # its payment was going through as the page closed
    return old_url, new_url


@pytest.mark.parametrize("webhook", [True, False])
async def test_a_payment_on_an_old_page_after_a_newer_checkout_gives_the_plan(http, square, webhook):
    ns, headers = await _namespace()
    old_url, new_url = await _two_checkouts(http, square, headers, ns)
    payment = square.pay(old_url)
    if webhook:
        assert (await http.post("/v1/billing/square", **event("payment", payment))).status_code == 200
    else:
        await billing.sweep()           # the webhook was lost
    acct = await _account(http, headers)
    assert (acct["plan"], acct["billing"]["state"]) == ("pro", "active")
    assert new_url.rsplit("/", 1)[1] not in square.links        # the newer page can't be paid as well
    assert not (await billing._get(ns)).get("subscription_id")   # a payment on the newer one may still show
    record = await billing._get(ns)
    record["old_checkouts"][0]["closed_at"] -= billing.LINK_DAYS * 86400 + 1
    await billing._save(ns, record)
    await billing.sweep()                                        # let go with nothing paid: now it is the one
    assert (await billing._get(ns))["subscription_id"] == next(iter(square.subs))


async def test_paying_both_an_old_and_a_new_page_raises_an_alarm(http, square, caplog):
    ns, headers = await _namespace()
    old_url, new_url = await _two_checkouts(http, square, headers, ns)
    square.pay(new_url, customer="CUST")
    await billing.sweep()
    square.pay(old_url, customer="CUST")
    await billing.sweep()
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"
    first, second = square.subs.values()
    said = await _alarms(caplog)                                      # refund the second one by hand
    assert any("twice" in m or "older checkout" in m for m in said)
    assert all(len([m for m in said if s["id"] in m and "could belong" in m]) == 1 for s in (first, second))
    assert not (await billing._get(ns)).get("subscription_id") and not first.get("canceled_date")
    assert not second.get("canceled_date")                      # either could be either payment's: none guessed
    await billing.attach(ns, first["id"])                       # the operator decides
    await billing.sweep()
    assert second["canceled_date"] and not first.get("canceled_date")   # the other one is now the stray's alone


async def test_an_old_page_is_watched_only_for_a_few_days(http, square):
    ns, headers = await _namespace()
    await _two_checkouts(http, square, headers, ns)
    record = await billing._get(ns)
    assert len(record["old_checkouts"]) == 1
    record["old_checkouts"][0]["closed_at"] -= billing.LINK_DAYS * 86400 + 1
    await billing._save(ns, record)
    await billing.sweep()
    assert not (await billing._get(ns)).get("old_checkouts")


async def test_an_old_page_paid_at_the_wrong_price_keeps_the_open_checkout(http, square, caplog):
    ns, headers = await _namespace()
    old_url, new_url = await _two_checkouts(http, square, headers, ns)
    square.pay(old_url)["amount_money"] = {"amount": 1, "currency": "JPY"}
    await billing.sweep()
    assert len(await _alarms(caplog)) == 1      # not counted; whose subscription is unsure only if the page stays unpaid
    assert (await billing._get(ns))["pending"]["url"] == new_url
    square.pay(new_url)
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"


async def test_an_old_page_whose_payment_is_still_going_through_is_kept_past_the_few_days(http, square):
    ns, headers = await _namespace()
    old_url, _ = await _two_checkouts(http, square, headers, ns)
    payment = square.pay(old_url)
    payment["status"] = "APPROVED"
    record = await billing._get(ns)
    record["old_checkouts"][0]["closed_at"] -= billing.LINK_DAYS * 86400 + 1
    await billing._save(ns, record)
    await billing.sweep()
    payment["status"] = "COMPLETED"
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"


# ── subscriptions Etch must stop: a payment not counted, a purchase replaced (card 1289) ──

def _ago(thing, days):
    thing["created_at"] = (datetime.now(UTC) - timedelta(days=days)).isoformat()


async def test_a_payment_not_of_our_price_has_its_subscription_cancelled(http, square, caplog):
    _, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    payment = square.pay(url, subscribe=False)
    payment["amount_money"] = {"amount": 1, "currency": "USD"}
    await http.post("/v1/billing/square", **event("payment", payment))
    sub = square.subscribe(square.links[url.rsplit("/", 1)[1]])   # Square starts it a little later
    await billing.sweep()
    assert sub["canceled_date"]
    assert (await _account(http, headers))["plan"] == "free"
    assert any(sub["id"] in m and "cancelled" in m for m in await _alarms(caplog))
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    mine = square.subscribe(square.links[url.rsplit("/", 1)[1]])  # buying again: never the new one
    square.pay(url, subscribe=False)
    await billing.sweep()
    assert not mine.get("canceled_date") and (await _account(http, headers))["plan"] == "pro"


async def test_an_unfound_subscription_keeps_the_plan_and_can_be_cancelled_after_31_days(http, square, caplog):
    ns, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    await http.post("/v1/billing/square", **event("payment", square.pay(url, subscribe=False)))
    await _age(ns, asked_at=40 * 86400, paid_at=40 * 86400)
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "pro"       # Square may still be charging them
    res = await http.post("/v1/account/cancel", headers=headers)
    assert res.status_code == 200 and res.json()["state"] in ("ending", "ended")
    sub = square.subscribe(square.links[url.rsplit("/", 1)[1]])
    _ago(sub, 40)
    await billing.sweep()
    assert sub["canceled_date"]


async def test_a_new_purchase_keeps_looking_for_the_lost_subscription_and_stops_it(http, square, caplog):
    ns, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    old_link = square.links[url.rsplit("/", 1)[1]]
    lost = square.pay(url, subscribe=False)
    await http.post("/v1/billing/square", **event("payment", lost))
    await _age(ns, asked_at=40 * 86400, paid_at=40 * 86400)
    square.refund(lost)                                            # ends the plan; cancelling alone no longer does
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "free"
    await _buy(http, square, headers)                              # buys again; the lost one could own the new one
    new = next(iter(square.subs.values()))
    assert not (await billing._get(ns)).get("subscription_id")
    old = square.subscribe(old_link)                               # the lost one turns up at last
    _ago(old, 40)
    await billing.sweep()                                          # only the lost one could own it, so it is stopped
    await billing.sweep()                                          # and then the new one is the new purchase's alone
    assert old["canceled_date"] and not new.get("canceled_date")
    assert (await billing._get(ns))["subscription_id"] == new["id"]
    assert (await _account(http, headers))["billing"]["state"] == "active"
    assert any(old["id"] in m and lost["id"] in m for m in await _alarms(caplog))


async def test_the_operator_attaches_a_subscription_found_by_hand(http, square, monkeypatch):
    ns, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    await http.post("/v1/billing/square", **event("payment", square.pay(url, subscribe=False)))
    sub = square.subscribe(square.links[url.rsplit("/", 1)[1]])
    sub["customer_id"] = "CUST_OTHER"                              # why Etch couldn't find it
    with pytest.raises(LookupError):
        await billing.attach(ns, "sub_nope")
    await billing.attach(ns, sub["id"])
    assert (await billing._get(ns))["subscription_id"] == sub["id"]
    square.renewal_fails(sub, days_ago=billing.GRACE_DAYS + 1)
    await billing.sweep()
    assert (await _account(http, headers))["plan"] == "free"       # followed like any other
    b, _ = await _namespace("other")
    with pytest.raises(ValueError):
        await billing.attach(b, sub["id"])                         # no payment of its own, and taken


async def test_a_stray_square_cannot_stop_never_holds_up_the_plan(http, square, monkeypatch):
    _, headers = await _namespace()
    url = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    payment = square.pay(url)
    payment["amount_money"] = {"amount": 1, "currency": "USD"}
    stray = next(iter(square.subs.values()))
    real = billing._cancel_by_id

    async def refuse(sub_id):
        if sub_id == stray["id"]:
            raise billing.SquareError("down", 503)
        await real(sub_id)

    monkeypatch.setattr(billing, "_cancel_by_id", refuse)
    await billing.sweep()
    await _buy(http, square, headers)
    assert (await _account(http, headers))["plan"] == "pro"
    monkeypatch.setattr(billing, "_cancel_by_id", real)
    await billing.sweep()
    assert stray["canceled_date"]


async def test_a_checkout_page_is_handed_out_again_only_with_time_left_to_pay(http, square):
    ns, headers = await _namespace()
    first = (await http.post("/v1/account/checkout", headers=headers)).json()["url"]
    record = await billing._get(ns)
    record["pending"]["asked_at"] -= billing.REUSE_SECONDS - billing.LATE_SECONDS + 1   # the sweep closes it soon
    await billing._save(ns, record)
    assert (await http.post("/v1/account/checkout", headers=headers)).json()["url"] != first


async def test_a_closed_page_whose_order_square_cannot_show_still_owns_a_later_subscription(http, square, caplog):
    x, hx = await _namespace("other")
    await http.post("/v1/account/checkout", headers=hx)
    record = await billing._get(x)
    square.broken[record["pending"]["order_id"]] = "500"
    record["pending"]["asked_at"] -= billing.REUSE_SECONDS + 1
    await billing._save(x, record)
    await billing.sweep()
    await _close_page_of(x, 3600)                                # it may have been paid as it closed
    y, hy = await _namespace()
    await _buy(http, square, hy)
    sub = next(iter(square.subs.values()))
    assert not (await billing._get(y)).get("subscription_id")
    said = [m for m in await _alarms(caplog) if sub["id"] in m]
    assert len(said) == 1 and f"{x} checkout" in said[0] and "order unreadable" in said[0]
