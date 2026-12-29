"""
billing.py — paying for an Etch plan through Square's hosted checkout.

Off unless every SQUARE_* setting below is there (see docs/BILLING.md). Off, Etch behaves
exactly as without this module: no prices, no checkout, no webhook route, no sweep.

Square is the only source of truth. A webhook, and the hourly sweep, both do the same
thing: sync(), which reads the namespace's payment, subscription and newest invoice back
from Square and works out the plan from them. What a webhook *says* is never trusted,
only what it is about, so repeated, late and out-of-order events change nothing. If
Square can't be reached nobody's plan changes. Card data never reaches this server.

Rising Sun's products share one Square account, so we see the others' events. Anything
not matched to one of our own checkouts (by order id, never by the note) is ignored without
error. A payment counts once: etch_billing_payments.payment_id is unique.

    SQUARE_ENVIRONMENT      "sandbox" or "production" (no default)
    SQUARE_ACCESS_TOKEN, SQUARE_LOCATION_ID
    SQUARE_WEBHOOK_KEY      signature key of the webhook
    SQUARE_WEBHOOK_URL      exactly as registered with Square
    SQUARE_PLAN_VARIATION   Square subscription plan variation for Pro, monthly
    ETCH_SALES_OPEN=1       new checkouts allowed; without it, the sweep closes unpaid checkout pages
                            and existing customers are still followed
    ETCH_PUBLIC_URL         where checkout returns to (default https://etch.locker)
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import time
import unicodedata
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlencode, urlparse

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from . import plans
from .db import get_session
from .models import BillingAccount, BillingAlarm, BillingPayment

logger = logging.getLogger(__name__)

GRACE_DAYS = 14
LINK_DAYS = 3                # a closed checkout page is watched this long for a payment still going through
REUSE_SECONDS = 3600         # an unpaid checkout page is closed this long after it opened (at once when sales are closed)
LATE_SECONDS = 600           # a closed page owns no subscription made longer than this after it closed
FIND_SECONDS = 600           # a paid checkout still without its subscription after this raises an alarm
ASIDE_SECONDS = 86400        # a checkout whose order Square can't show this long is set aside, with an alarm
SWEEP_SECONDS = 3600
API_VERSION = "2026-11-18"
HOSTS = {"sandbox": "https://connect.squareupsandbox.com", "production": "https://connect.squareup.com"}
PUBLIC_HOSTS = ("etch.locker", "assent.to")   # sandbox is refused on these
LIVE = ("active", "ending", "past_due")   # states that include the paid plan
PAID_INVOICE = ("PAID", "PARTIALLY_REFUNDED", "REFUNDED")   # invoices that paid for a period
CURRENCY = "USD"
STATEMENT_NOTE = "Your card statement shows Rising Sun's Square business name, not Etch."

Record = dict[str, Any]

_transport: httpx.AsyncBaseTransport | None = None   # replaced in tests
_warned: list[bool] = []
_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_disputes_done: set[str] = set()   # disputes the sweep already handled in this process
_claims = asyncio.Lock()   # one subscription claim decided and saved at a time (Etch runs one worker)
LOST_DISPUTES = ("LOST", "ACCEPTED")           # the bank took the money back: the plan ends
SETTLED_DISPUTES = ("WON", "INQUIRY_CLOSED")   # the money stayed with us: nothing changes


class SquareError(Exception):
    """Square refused or couldn't be reached."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class AlreadyPaid(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    host: str
    token: str
    location: str
    variation: str
    webhook_key: str
    webhook_url: str
    site: str


def settings() -> Settings | None:
    """None unless everything is set: half a setup must not take money."""
    e = os.environ.get
    env = e("SQUARE_ENVIRONMENT", "").strip()
    needed = [e(f"SQUARE_{n}", "").strip() for n in (
        "ACCESS_TOKEN", "LOCATION_ID", "PLAN_VARIATION", "WEBHOOK_KEY", "WEBHOOK_URL")]
    if env not in HOSTS or not all(needed):
        return None
    token, location, variation, key, url = needed
    site = e("ETCH_PUBLIC_URL", f"https://{PUBLIC_HOSTS[0]}").strip().rstrip("/")
    if env == "sandbox" and any(_is_public(u) for u in (url, site)):
        if not _warned:
            _warned.append(True)
            logger.warning("Billing off: SQUARE_ENVIRONMENT=sandbox on the public site")
        return None
    return Settings(HOSTS[env], token, location, variation, key, url, site)


def _is_public(url: str) -> bool:
    """True if *url* may lead to the public site, including anything we can't be sure about."""
    try:
        parts = urlparse(url)
        host = unicodedata.normalize("NFKC", unquote(parts.hostname or "")).replace("\u3002", ".")
    except ValueError:
        return True
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc or "\\" in url:
        return True
    host = host.lower().rstrip(".")
    return any(host == h or host.endswith("." + h) for h in PUBLIC_HOSTS)


def sales_open() -> bool:
    """A switch of its own: closing sales keeps following those who already pay."""
    return settings() is not None and os.environ.get("ETCH_SALES_OPEN", "").strip() == "1"


async def _square(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    s = settings()
    if s is None:
        raise SquareError("not set up")
    try:
        async with httpx.AsyncClient(base_url=s.host, timeout=5, transport=_transport) as http:
            r = await http.request(method, path, json=body, headers={
                "Authorization": f"Bearer {s.token}", "Square-Version": API_VERSION})
        data = r.json() if r.content else {}
    except (httpx.HTTPError, ValueError) as exc:
        raise SquareError(f"{method} {path}: {type(exc).__name__}") from exc
    if r.status_code >= 400:
        codes = ", ".join(str(e.get("code")) for e in data.get("errors", []))
        raise SquareError(f"{method} {path}: {r.status_code} {codes}", r.status_code)
    return data


# ---------------------------------------------------------------------------
# Records (etch_billing: one JSON record per namespace, Square's ids and dates only)
# ---------------------------------------------------------------------------

async def _load() -> dict[str, Record]:
    async with get_session() as session:
        rows = (await session.execute(select(BillingAccount))).scalars().all()
    return {r.namespace_id: json.loads(r.record_json) for r in rows}


async def _get(ns: str) -> Record | None:
    async with get_session() as session:
        raw = await session.scalar(select(BillingAccount.record_json).where(BillingAccount.namespace_id == ns))
    return json.loads(raw) if raw else None


async def _save(ns: str, record: Record) -> None:
    async with get_session() as session:
        row = await session.scalar(select(BillingAccount).where(BillingAccount.namespace_id == ns))
        if row is None:
            session.add(BillingAccount(namespace_id=ns, record_json=json.dumps(record)))
        else:
            row.record_json = json.dumps(record)


async def _claim_payment(ns: str, payment_id: str) -> bool:
    """True if this payment is this namespace's. The unique key gives a payment id to one namespace, once."""
    try:
        async with get_session() as session:
            session.add(BillingPayment(payment_id=payment_id, namespace_id=ns))
        return True
    except IntegrityError:
        async with get_session() as session:
            holder = await session.scalar(select(BillingPayment.namespace_id).where(
                BillingPayment.payment_id == payment_id))
        return holder == ns


def lock(ns: str) -> asyncio.Lock:
    """Hold this around anything that reads a record and then acts on it."""
    return _locks[ns]


# ---------------------------------------------------------------------------
# Reading Square
# ---------------------------------------------------------------------------

def _timestamp(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def _today() -> date:
    return datetime.now(UTC).date()


def _note(ns: str) -> str:
    return f"Etch account {ns}"


def _price() -> dict[str, Any]:
    return {"amount": plans.PLANS[plans.PAID_PLAN]["price_cents"], "currency": CURRENCY}


async def _alarm(ns: str, record: Record, key: str, message: str, *args: Any) -> None:
    """
    Something an operator must look at in Square, once per namespace and *key*. Saved in etch_billing_alarms at once,
    even if *record* is never saved; `etch-billing alarms` hands it to deploy/etch-billing-alarms.sh, which sends it
    to Alex, so name the namespace, Square ids and amounts, never customer data. Also logged.
    """
    if key in record.get("alarms", []):
        return
    record["alarms"] = [*record.get("alarms", []), key]
    text = message % args
    try:
        async with get_session() as session:
            session.add(BillingAlarm(namespace_id=ns, key=key, message=text))
    except IntegrityError:
        return   # raised by an earlier sync whose record wasn't saved: already queued
    logger.critical("Billing ALARM: %s", text)


async def unsent_alarms() -> list[BillingAlarm]:
    async with get_session() as session:
        return list((await session.scalars(select(BillingAlarm).where(BillingAlarm.sent_at.is_(None))
                                            .order_by(BillingAlarm.id))).all())


async def mark_alarms_sent(ids: list[int]) -> None:
    async with get_session() as session:
        await session.execute(update(BillingAlarm).where(BillingAlarm.id.in_(ids), BillingAlarm.sent_at.is_(None))
                              .values(sent_at=datetime.now(UTC).replace(tzinfo=None)))


def _refunded(payment: dict[str, Any]) -> bool:
    paid = (payment.get("amount_money") or {}).get("amount") or 0
    back = (payment.get("refunded_money") or {}).get("amount") or 0
    return paid > 0 and back >= paid


async def _order_payments(order_id: str, payment_id: str | None) -> list[dict[str, Any]]:
    """
    The payments on this checkout's order. The order id alone decides: it comes from our own
    saved checkout and is unique, while Square may leave the note off a payment.
    """
    ids = [payment_id] if payment_id else []
    order = (await _square("GET", f"/v2/orders/{order_id}")).get("order")
    if not order:
        raise SquareError(f"GET /v2/orders/{order_id}: no order")
    ids += [t.get("payment_id") or t["id"] for t in order.get("tenders") or []]
    payments = [(await _square("GET", f"/v2/payments/{i}"))["payment"] for i in dict.fromkeys(ids)]
    return [p for p in payments if p.get("order_id") == order_id]


async def _completed_payment(order_id: str, payment_id: str | None) -> dict[str, Any] | None:
    """The finished payment for this checkout, if there is one."""
    return next((p for p in await _order_payments(order_id, payment_id) if p.get("status") == "COMPLETED"), None)


def _purchases(record: Record) -> list[Record]:
    """
    A record's payments whose subscription is (or was) followed: its own, the strays to stop, then
    the earlier purchases this namespace bought again after, kept so their renewals are still known.
    """
    return [*([record] if record.get("payment_id") else []), *record.get("strays", []),
            *record.get("old_subscriptions", [])]


UNREAD = "order unreadable"
NO_PAYMENT = "no payment seen"


async def _payer(order_id: str) -> tuple[str, str | None] | str | None:
    """(payment id, customer) of the finished payment on a checkout's order; None if Square shows none, UNREAD if it
    can't show the order."""
    try:
        p = await _completed_payment(order_id, None)
    except SquareError as exc:
        logger.warning("Billing: checkout order %s not read: %s", order_id, exc)
        return UNREAD
    return (p["id"], p.get("customer_id")) if p else None


async def _read_order(ns: str, record: Record, checkout: Record,
                      payment_id: str | None = None) -> tuple[Record, list[dict[str, Any]] | None]:
    """
    (*record*, the payments on *checkout*'s order), the payments None if Square can't show the order (an error, a
    timeout, "order": null). That holds up nothing else: an alarm once it lasts FIND_SECONDS, and _place_payment sets
    the checkout aside after ASIDE_SECONDS.
    """
    oid, unread = checkout["order_id"], dict(record.get("unread", {}))
    try:
        payments = await _order_payments(oid, payment_id)
    except SquareError as exc:
        logger.warning("Billing: %s checkout order %s not read: %s", ns, oid, exc)
        since = unread.setdefault(oid, time.time())
        record = {**record, "unread": unread}
        if time.time() - since > FIND_SECONDS:
            await _alarm(ns, record, f"unread:{oid}", "%s: Square can't show checkout order %s (%s), so a payment on "
                         "it isn't placed; Etch keeps trying and sets it aside after a day", ns, oid, exc)
        return record, None
    if unread.pop(oid, None) is not None:
        record = {k: v for k, v in record.items() if k != "unread"}
        record = {**record, "unread": unread} if unread else record
    return record, payments


def _owners(sub: dict[str, Any], records: dict[str, Record], payers: dict[str, Any]) -> list[str]:
    """
    Every purchase or checkout of ours that could have started *sub*: the same customer's (a checkout's customer may
    not be known yet), still without a subscription, asked for before it. A payment without a customer starts none. A
    page closed with no payment seen owns only what was made before it closed, or up to LATE_SECONDS after (a payment
    that was going through). *payers* is _payer() of each checkout's order; a checkout not in it was opened since,
    and counts as unknown.
    """
    customer, out, made = sub.get("customer_id"), [], _timestamp(sub["created_at"])
    placed = {p["payment_id"] for r in records.values() for p in _purchases(r)}
    for ns, r in sorted(records.items()):
        out += [f"{ns} payment {p['payment_id']}" for p in _purchases(r) if not p.get("subscription_id")
                and p.get("customer_id") == customer and made >= p["asked_at"] - 60]
        for c in _checkouts(r):
            payer = payers.get(c["order_id"])
            if made < c["asked_at"] - 60:
                continue
            if isinstance(payer, tuple):
                if payer[0] not in placed and payer[1] in (None, customer):
                    out.append(f"{ns} checkout {c['order_id']} (paid by {payer[0]})")
            elif payer == UNREAD or made <= c.get("closed_at", made) + LATE_SECONDS:   # unread: may have been paid
                out.append(f"{ns} checkout {c['order_id']} ({payer or NO_PAYMENT})")
    return out


async def _subscriptions_of(customer: str) -> list[dict[str, Any]]:
    """The customer's subscriptions to our plan, as Square has them."""
    s = settings()
    assert s is not None
    return [x for x in (await _square("POST", "/v2/subscriptions/search", {"query": {"filter": {
        "customer_ids": [customer], "location_ids": [s.location]}}})).get("subscriptions") or []
        if x.get("plan_variation_id") == s.variation]


async def _renews(sub: dict[str, Any], order_id: str | None) -> bool:
    """True if one of *sub*'s invoices was paid by the payment on *order_id*."""
    for i in sub.get("invoice_ids") or []:
        if (await _square("GET", f"/v2/invoices/{i}"))["invoice"].get("order_id") == order_id:
            return True
    return False


def _with_subscription(record: Record, purchase: Record, sub_id: str) -> Record:
    """*record* with *purchase* (itself or a stray, which is then to be stopped) given *sub_id*."""
    if purchase["payment_id"] == record.get("payment_id"):
        return {**record, "subscription_id": sub_id}
    return {**record, "strays": [{**p, "subscription_id": sub_id, "stopping": True}
                                 if p["payment_id"] == purchase["payment_id"] else p for p in record["strays"]]}


async def _find_subscription(ns: str, record: Record, purchase: Record) -> tuple[Record, str | None]:
    """
    (*record*, the subscription *purchase* started), *purchase* being the record or one of its strays. Square links
    the two only through the customer, and one customer can pay for several namespaces, so a subscription is taken
    only if this purchase is the only purchase or checkout of ours that could own it, and the only such subscription.
    Then it is saved at once. Otherwise nothing is attached, nothing changes at Square, the plans stay on, and one alarm
    names the subscription and every candidate, for the operator to attach by hand.
    """
    customer = purchase.get("customer_id")
    if not customer or settings() is None:
        return record, None
    found = await _subscriptions_of(customer)
    if not found:
        return record, None
    payers = {c["order_id"]: await _payer(c["order_id"])
              for r in [*(await _load()).values(), record] for c in _checkouts(r)}
    me, sub_id = f"{ns} payment {purchase['payment_id']}", None
    # Our own records read again after Square's last answer, and the claim saved, in one transaction.
    async with _claims, get_session() as session:
        rows = {r.namespace_id: r for r in (await session.execute(select(BillingAccount))).scalars()}
        records = {**{n: json.loads(r.record_json) for n, r in rows.items()}, ns: record}
        taken = {p.get("subscription_id") for r in records.values() for p in _purchases(r)}
        mine = {x["id"]: owners for x in found if x["id"] not in taken
                for owners in [_owners(x, records, payers)] if me in owners}
        if len(alone := [x for x, owners in mine.items() if owners == [me]]) == 1:
            sub_id = alone[0]
            record = _with_subscription(record, purchase, sub_id)
            rows[ns].record_json = json.dumps(record)
    made = {x["id"]: _timestamp(x["created_at"]) for x in found}
    for x, owners in ({} if sub_id else mine).items():
        others = [o for o in owners if o != me]
        if time.time() - made[x] < FIND_SECONDS and others and all(o.endswith(f"({NO_PAYMENT})") for o in others):
            continue   # only pages with no payment seen besides: mostly settles by itself
        await _alarm("*", {}, f"unsure:{x}",   # one per subscription, whichever namespaces it could be
                     "subscription %s could belong to any of: %s. Nothing attached or cancelled, plans left on; find "
                     "whose it is, then run etch-billing attach-subscription, or cancel it in Square if it is a payment's "
                     "that gives no plan", x, "; ".join(owners))
    return record, sub_id


def _stray(record: Record, payment: dict[str, Any], asked_at: float) -> None:
    """A payment that doesn't give the plan: the subscription it started is looked for and cancelled."""
    if payment.get("customer_id") and all(p["payment_id"] != payment["id"] for p in record.get("strays", [])):
        record["strays"] = [*record.get("strays", []), {
            "payment_id": payment["id"], "customer_id": payment.get("customer_id"), "asked_at": asked_at,
            "paid_at": _timestamp(payment["created_at"])}]


async def _stop_strays(ns: str, record: Record) -> Record:
    """
    *record* (already saved) with its strays' subscriptions cancelled, as each is found; the sweep
    keeps looking. A Square error here is logged and never holds up the rest of the sync.
    """
    for p in list(record.get("strays", [])):
        try:
            if not (sub_id := p.get("subscription_id")):
                record, sub_id = await _find_subscription(ns, record, p)
            elif not p.get("stopping"):
                continue
            if not sub_id:
                continue
            await _cancel_by_id(sub_id)
        except SquareError as exc:
            logger.warning("Billing: %s stray %s not checked: %s", ns, p["payment_id"], exc)
            continue
        record = {**record, "strays": [{k: v for k, v in x.items() if k != "stopping"}
                                       if x["payment_id"] == p["payment_id"] else x for x in record["strays"]]}
        await _alarm(ns, record, f"stray:{sub_id}",
                     "%s: subscription %s, started by payment %s which gives no plan, found and "
                     "cancelled; refund what it charged", ns, sub_id, p["payment_id"])
        await _save(ns, record)
    return record


def _unpaid_since(invoice: dict[str, Any] | None) -> date | None:
    if not invoice or invoice.get("status") not in ("UNPAID", "PARTIALLY_PAID", "FAILED"):
        return None
    due = [p["due_date"] for p in invoice.get("payment_requests") or [] if p.get("due_date")]
    since = date.fromisoformat(min(due) if due else invoice["created_at"][:10])
    return since if since < _today() else None   # Square may still be charging the card today


async def _cancel_subscription(sub: dict[str, Any]) -> None:
    if sub["status"] in ("ACTIVE", "PENDING") and not sub.get("canceled_date"):
        await _square("POST", f"/v2/subscriptions/{sub['id']}/cancel")


async def _cancel_by_id(sub_id: str) -> None:
    await _cancel_subscription((await _square("GET", f"/v2/subscriptions/{sub_id}"))["subscription"])


async def _read_subscription(record: Record, first_refunded: bool) -> Record:
    """
    *record* with state, until and pay_url as Square has them now. A refund counts only on the
    newest paid period: the newest paid invoice, or the first payment if no invoice is newer.
    """
    sub = (await _square("GET", f"/v2/subscriptions/{record['subscription_id']}"))["subscription"]
    invoice = paid = None
    for i in sub.get("invoice_ids") or []:   # newest first
        found = (await _square("GET", f"/v2/invoices/{i}"))["invoice"]
        invoice = invoice or found
        if found.get("status") in PAID_INVOICE:
            paid = found
            break
    if paid and _timestamp(paid["created_at"]) > record["paid_at"] + 86400:   # a renewal since the first payment
        first_refunded = False
    since = _unpaid_since(invoice)
    until, pay_url = sub.get("charged_through_date"), None
    if first_refunded or (paid and paid["status"] == "REFUNDED"):
        # A refund takes back the period it paid for.
        state, until = "refunded", _today().isoformat()
        await _cancel_subscription(sub)
    elif sub["status"] not in ("ACTIVE", "PENDING"):
        state = "ended"
        until = sub.get("canceled_date") or until
    elif since:
        last = since + timedelta(days=GRACE_DAYS)
        state, until = ("past_due" if _today() <= last and not sub.get("canceled_date") else "unpaid"), last.isoformat()
        link = invoice.get("public_url") or ""   # type: ignore[union-attr]
        pay_url = link if link.startswith("https://") else None
        if state == "unpaid":
            await _cancel_subscription(sub)
    elif sub.get("canceled_date"):
        state, until = "ending", sub["canceled_date"]
    else:
        state = "active"
    return {**record, "state": state, "until": until, "pay_url": pay_url}


def _checkouts(record: Record) -> list[Record]:
    """The checkouts a payment may still arrive on: the open one, then those closed in the last LINK_DAYS."""
    return [c for c in (record.get("pending"), *record.get("old_checkouts", [])) if c]


def _with_old(record: Record, old: list[Record]) -> Record:
    out = {k: v for k, v in record.items() if k != "old_checkouts"}
    return {**out, "old_checkouts": old} if old else out


def _retire(record: Record, checkout: Record, watch: bool = False) -> Record:
    """*record* without *checkout*. With *watch*, a closed page whose payment may still be going
    through, it stays among old_checkouts for LINK_DAYS."""
    old = [c for c in record.get("old_checkouts", []) if c["order_id"] != checkout["order_id"]]
    if watch:
        old.append({**checkout, "closed_at": time.time()})
    if (record.get("pending") or {}).get("order_id") == checkout["order_id"]:
        record = {k: v for k, v in record.items() if k != "pending"}
    return _with_old(record, old)


async def _delete_link(link_id: str) -> None:
    try:
        await _square("DELETE", f"/v2/online-checkout/payment-links/{link_id}")
    except SquareError as exc:
        if exc.status != 404:   # 404: already gone, which is what we want
            raise


async def _place_payment(ns: str, record: Record, payment_id: str | None) -> Record:
    """*record* with a finished payment on one of its checkouts placed, if there is one."""
    old = []
    for c in record.get("old_checkouts", []):
        since = record.get("unread", {}).get(c["order_id"])
        if since and time.time() - since > ASIDE_SECONDS:
            await _alarm(ns, record, f"aside:{c['order_id']}", "%s: Square hasn't shown checkout order %s for a day; "
                         "set aside, no longer watched or counted as anyone's. Look at it in Square, and if it was "
                         "paid, refund it there and cancel the subscription it started", ns, c["order_id"])
            unread = {k: v for k, v in record["unread"].items() if k != c["order_id"]}
            record = {**{k: v for k, v in record.items() if k != "unread"}, **({"unread": unread} if unread else {}),
                      "set_aside": [*record.get("set_aside", []), c]}
            continue
        if time.time() - c["closed_at"] < LINK_DAYS * 86400:
            old.append(c)
            continue
        # Kept past LINK_DAYS while a payment on it is still going through (or can't be seen), so none is ever lost.
        record, payments = await _read_order(ns, record, c)
        if payments is None or any(p.get("status") not in ("FAILED", "CANCELED") for p in payments):
            old.append(c)
    record = _with_old(record, old)
    for checkout in _checkouts(record):
        record, payments = await _read_order(ns, record, checkout, payment_id)
        payment = next((p for p in payments or [] if p.get("status") == "COMPLETED"), None)
        if not payment or payment["id"] == record.get("payment_id"):
            continue
        price = checkout.get("price") or _price()
        if payment.get("amount_money") != price:
            # Not counted, and the checkout is let go so the customer can buy again.
            await _alarm(ns, record, f"price:{payment['id']}",
                         "%s: payment %s is %s, not our price %s; not counted. Refund "
                         "it; Etch cancels the subscription it started once found", ns, payment["id"],
                         payment.get("amount_money"), price)
            _stray(record, payment, checkout["asked_at"])
        elif record.get("state") in LIVE:
            # An old page and a newer one both paid: the plan is already on.
            await _alarm(ns, record, f"twice:{payment['id']}",
                         "%s: payment %s paid an older checkout while already on the "
                         "paid plan (paid by %s, subscription %s); refund it. Etch cancels the subscription it started "
                         "once found", ns, payment["id"], record.get("payment_id"), record.get("subscription_id"))
            _stray(record, payment, checkout["asked_at"])
        elif await _claim_payment(ns, payment["id"]):
            pending = record.get("pending")
            if pending and pending["order_id"] != checkout["order_id"]:
                # Paid on an old page: close the newer one so it can't be paid as well.
                await _delete_link(pending["link_id"])
                record = _retire(record, pending, watch=True)
            record = _retire(record, checkout)
            strays, olds = record.get("strays", []), record.get("old_subscriptions", [])
            if record.get("subscription_id"):
                # The purchase this one replaces: kept, so a chargeback on one of its renewals is still found.
                olds = [*olds, {k: record.get(k) for k in ("payment_id", "customer_id", "subscription_id")}]
            elif record.get("payment_id") and record.get("customer_id"):
                # The purchase this one replaces never found its subscription: keep looking, to stop it.
                strays = [*strays, {k: record[k] for k in ("payment_id", "customer_id", "asked_at", "paid_at")}]
            return _with_old({"tier": record.get("tier"), "asked_at": checkout["asked_at"], "strays": strays,
                              "old_subscriptions": olds, "alarms": record.get("alarms", []),
                              **{k: record[k] for k in ("unread", "set_aside") if k in record},
                              "payment_id": payment["id"], "customer_id": payment.get("customer_id"),
                              "paid_at": _timestamp(payment["created_at"])},
                             record.get("old_checkouts", []))
        else:
            continue   # another namespace's payment
        record = _retire(record, checkout)
    return record


async def _sync_locked(ns: str, payment_id: str | None = None) -> Record | None:
    before = await _get(ns)
    if before is None:
        return None
    record = await _place_payment(ns, dict(before), payment_id)
    if record.get("payment_id"):
        first = (await _square("GET", f"/v2/payments/{record['payment_id']}"))["payment"]
        record["customer_id"] = record.get("customer_id") or first.get("customer_id")
        if not record.get("subscription_id"):
            record, found = await _find_subscription(ns, record, record)
            record["subscription_id"] = found
        sub_id = record["subscription_id"]
        if sub_id and record.pop("cancel_asked", False):
            await _cancel_by_id(sub_id)
        if record.get("disputed"):
            # A chargeback lost: the bank took the money back, so the plan ends and nothing renews.
            record.update(state="disputed", until=_today().isoformat(), pay_url=None)
            if sub_id:
                await _cancel_by_id(sub_id)
        elif sub_id:
            record = await _read_subscription(record, _refunded(first))
        elif _refunded(first):
            record.update(state="refunded", until=_today().isoformat(), pay_url=None)
        else:
            # They paid, and Square may go on charging them, so the plan stays on while we keep looking
            # (the sweep never stops), cancelled or not.
            if time.time() - record["paid_at"] > FIND_SECONDS:
                await _alarm(ns, record, f"no-subscription:{record['payment_id']}",
                             "%s: payment %s has no subscription in "
                             "Square; find it and run etch-billing attach-subscription, or cancel what charges that "
                             "payment's customer", ns, record["payment_id"])
            record.update(state="ending" if record.get("cancel_asked") else "active", until=None, pay_url=None)
        tier = plans.PAID_PLAN if record["state"] in LIVE else plans.DEFAULT_PLAN
        if tier != record.get("tier"):   # only on a change, so a plan the operator set stays
            await plans.set_plan(ns, tier)
            record["tier"] = tier
            logger.info("Billing: %s is now %s (%s)", ns, tier, record["state"])
    if record != before:
        await _save(ns, record)   # first, so the subscription just found is taken before strays look
    return await _stop_strays(ns, record)


async def sync(ns: str, payment_id: str | None = None) -> Record | None:
    """Bring one namespace in line with Square. Raises, changing nothing, if Square can't be read."""
    async with lock(ns):
        return await _sync_locked(ns, payment_id)


# ---------------------------------------------------------------------------
# What customers do — none of it can change a plan; only sync() can, from Square
# ---------------------------------------------------------------------------

async def _close_link(ns: str, record: Record) -> Record:
    """
    Close an unpaid checkout page so it can't be paid later. If it was paid just before it
    closed, or a payment on it is still going through, *record* comes back with its pending
    checkout, for the caller to sync (and close again at the next sweep).
    """
    pending = record.get("pending")
    if not pending:
        return record
    await _delete_link(pending["link_id"])
    record, payments = await _read_order(ns, record, pending)
    if payments is not None and any(p.get("status") not in ("FAILED", "CANCELED") for p in payments):
        return record
    return _retire(record, pending, watch=True)   # an order Square can't show is watched like any closed page


async def checkout(ns: str) -> str:
    """The address of a Square page where this namespace can pay for the paid plan."""
    s = settings()
    if s is None or not sales_open():
        raise SquareError("not on sale")
    async with lock(ns):
        record = await _sync_locked(ns) or {}
        if record.get("state") in LIVE:
            raise AlreadyPaid
        pending = record.get("pending")
        if pending and time.time() - pending["asked_at"] < REUSE_SECONDS - LATE_SECONDS:   # time left to pay on it
            return pending["url"]
        record = await _close_link(ns, record)
        if record.get("pending"):   # paid in the meantime
            if ((await _sync_locked(ns)) or {}).get("state") in LIVE:
                raise AlreadyPaid
            raise SquareError(f"checkout for {ns} paid but not yet placed")
        asked = time.time()
        plan = plans.PLANS[plans.PAID_PLAN]
        link = (await _square("POST", "/v2/online-checkout/payment-links", {
            "idempotency_key": str(uuid.uuid4()),
            "quick_pay": {"name": f"Etch {plan['name']}, monthly",
                          "price_money": _price(), "location_id": s.location},
            "checkout_options": {"subscription_plan_id": s.variation, "redirect_url": f"{s.site}/?paid"},
            "payment_note": _note(ns),
        }))["payment_link"]
        # Saved before the customer sees the page: a payment we can't place is the worst outcome.
        await _save(ns, {**record, "pending": {
            "order_id": link["order_id"], "link_id": link["id"], "url": link["url"], "asked_at": asked,
            "price": _price()}})
        return link["url"]


async def cancel(ns: str) -> Record | None:
    """Stop renewing. The plan stays until the end of what's been paid for."""
    async with lock(ns):
        record = await _sync_locked(ns)
        if not record or record.get("state") not in LIVE:
            return record
        if not record.get("subscription_id"):
            # Cancelled as soon as the sweep finds it; until then an operator must look.
            await _alarm(ns, record, f"cancel-unfound:{record['payment_id']}",
                         "%s asked to cancel, but its subscription isn't found; cancel it in "
                         "Square (payment %s)", ns, record["payment_id"])
            await _save(ns, {**record, "cancel_asked": True})
            return await _sync_locked(ns)
        await _cancel_by_id(record["subscription_id"])
        return await _sync_locked(ns)


async def attach(ns: str, sub_id: str) -> Record | None:
    """
    Operator only: *sub_id* is the subscription of this namespace's payment, found by hand in
    Square. From then on it is followed like any other.
    """
    async with lock(ns):
        record = await _get(ns) or {}
        if not record.get("payment_id"):
            raise ValueError(f"{ns} has no payment to attach a subscription to")
        if record.get("subscription_id"):
            raise ValueError(f"{ns} already follows subscription {record['subscription_id']}")
        if any(sub_id in {p.get("subscription_id") for p in _purchases(r)} for r in (await _load()).values()):
            raise ValueError(f"{sub_id} is already followed")
        try:
            await _square("GET", f"/v2/subscriptions/{sub_id}")
        except SquareError as exc:
            if exc.status == 404:
                raise LookupError(f"no subscription {sub_id} in Square") from exc
            raise
        async with _claims, get_session() as session:   # as in _find_subscription: read again, then saved
            rows = (await session.execute(select(BillingAccount))).scalars().all()
            if any(sub_id in {p.get("subscription_id") for p in _purchases(json.loads(r.record_json))} for r in rows):
                raise ValueError(f"{sub_id} is already followed")
            next(r for r in rows if r.namespace_id == ns).record_json = json.dumps({**record, "subscription_id": sub_id})
        return await _sync_locked(ns)


async def summary(ns: str) -> dict[str, Any]:
    """What GET /v1/account shows about billing. Reads nothing from Square; no prices unless on sale."""
    if settings() is None:
        return {"on_sale": False}
    record = await _get(ns) or {}
    out: dict[str, Any] = {"on_sale": sales_open(), "state": record.get("state", "none"),
                           "until": record.get("until"), "pay_url": record.get("pay_url")}
    if out["on_sale"]:
        out["price"] = {"plan": plans.PAID_PLAN, "amount_cents": plans.PLANS[plans.PAID_PLAN]["price_cents"],
                        "currency": CURRENCY, "per": "month"}
        out["statement_note"] = STATEMENT_NOTE
    return out


# ---------------------------------------------------------------------------
# Webhook and sweep
# ---------------------------------------------------------------------------

def signed_by_square(body: bytes, signature: str) -> bool:
    s = settings()
    if s is None or not signature:
        return False
    want = base64.b64encode(hmac.new(s.webhook_key.encode(), s.webhook_url.encode() + body, hashlib.sha256).digest())
    return hmac.compare_digest(want, signature.encode())


async def _first_paid_by(payment_id: str) -> str | None:
    """The namespace a purchase's first payment was claimed by, current or earlier purchase."""
    async with get_session() as session:
        return await session.scalar(select(BillingPayment.namespace_id).where(BillingPayment.payment_id == payment_id))


async def _paid_by(payment_id: str, records: dict[str, Record]) -> list[tuple[str, str, str]]:
    """
    (namespace, field, value) for what a payment paid, the record's *field* being *value* if it is the record's own
    purchase: a first payment's ("payment_id"), or a renewal's, through the customer, with the subscription it renewed
    ("subscription_id": current, stray or earlier). If it renews none we follow: ("lost", purchase payment id) for
    every purchase of that customer whose subscription isn't found, which it may be the renewal of.
    """
    ns = await _first_paid_by(payment_id)
    if ns:
        return [(ns, "payment_id", payment_id)]
    try:
        paid = (await _square("GET", f"/v2/payments/{payment_id}"))["payment"]
    except SquareError:
        return []
    # A renewal's payment: the one customer may pay for several namespaces and products, so match
    # the payment's order to an invoice of one of the namespace's subscriptions.
    found, lost = [], []
    for n, r in records.items():
        for p in _purchases(r):
            if p.get("customer_id") != paid.get("customer_id") or not paid.get("customer_id"):
                continue
            if not p.get("subscription_id"):
                lost.append((n, "lost", p["payment_id"]))
                continue
            try:
                sub = (await _square("GET", f"/v2/subscriptions/{p['subscription_id']}"))["subscription"]
            except SquareError as exc:
                if exc.status != 404:   # gone from Square: it renews nothing, so it matches nothing
                    raise
                continue
            if await _renews(sub, paid.get("order_id")):
                found.append((n, "subscription_id", p["subscription_id"]))
    return found or lost


async def _unfound_renewal(dispute: dict[str, Any], lost: list[tuple[str, str, str]],
                           records: dict[str, Record]) -> list[tuple[str, str, str]]:
    """
    A dispute on a payment that renews no subscription we follow (*lost*: _paid_by's purchases it may be the
    renewal of). Always an alarm if it could be ours. It is judged as that purchase's, which a lost one ends, only if
    there is exactly one such purchase and Square shows the payment renewed a subscription to our plan that nobody
    follows. Nothing at Square is touched.
    """
    payment_id = dispute["disputed_payment"]["payment_id"]
    paid = (await _square("GET", f"/v2/payments/{payment_id}"))["payment"]
    taken = {p.get("subscription_id") for r in records.values() for p in _purchases(r)}
    ours = bool(paid.get("customer_id")) and any([await _renews(x, paid.get("order_id"))
                                                  for x in await _subscriptions_of(paid["customer_id"])
                                                  if x["id"] not in taken])
    if len(lost) == 1 and ours:
        return [(lost[0][0], "payment_id", lost[0][2])]
    state = dispute.get("state")
    if state not in SETTLED_DISPUTES:   # *lost* is never empty: it could be ours
        await _alarm("*", {}, f"renewal-dispute:{dispute['id']}:{'lost' if state in LOST_DISPUTES else 'open'}",
                     "chargeback %s (%s) on payment %s, which renews no subscription Etch follows; Square %s it "
                     "renewed our plan. It could be the renewal of: %s. No plan changed, nothing cancelled; find whose "
                     "it is in Square and answer it there by %s", dispute["id"], state, payment_id,
                     "shows" if ours else "doesn't show",
                     "; ".join(f"{n} payment {p}" for n, _, p in lost), dispute.get("due_at"))
    return []


async def _chargeback(dispute: dict[str, Any]) -> None:
    """
    A dispute (chargeback), as read from Square. Open: an alarm with the answer-by date, the plan
    stays on. Lost or accepted: the plan ends and the subscription is cancelled. Won or closed:
    nothing. Only the purchase the disputed payment belongs to is touched, never a newer one.
    """
    dispute_id, state = dispute["id"], dispute.get("state")
    payment_id = (dispute.get("disputed_payment") or {}).get("payment_id")
    if not payment_id:
        return
    records = await _load()
    paid_by = await _paid_by(payment_id, records)
    if any(field == "lost" for _, field, _ in paid_by):
        paid_by = await _unfound_renewal(dispute, paid_by, records)
    for ns, field, value in paid_by:
        async with lock(ns):
            # Synced first, so a payment claimed but not yet saved is placed before it is judged.
            record = await _sync_locked(ns)
            if not record:
                continue
            before = dict(record)
            # A first payment is this purchase's only if it is the record's; a renewal only if it
            # renewed the record's own subscription, not a stray's or an earlier purchase's.
            current = record.get(field) == value
            if state in LOST_DISPUTES:
                await _alarm(ns, record, f"chargeback:{dispute_id}",
                             "%s: chargeback %s on payment %s %s; %s", ns, dispute_id,
                             payment_id, state, ("plan ended, subscription cancelled" if record.get("subscription_id")
                                                 else "plan ended; its subscription isn't found, cancel it in Square")
                             if current else "it paid for an earlier purchase, so the plan now is left alone")
                if current:
                    record["disputed"] = dispute_id
            elif state not in SETTLED_DISPUTES:
                await _alarm(ns, record, f"open-dispute:{dispute_id}",
                             "%s: chargeback %s opened on payment %s (%s); answer it in "
                             "Square by %s. The plan stays on unless it is lost", ns, dispute_id, payment_id,
                             dispute.get("reason"), dispute.get("due_at"))
            if record.get("disputed") == dispute_id and state not in LOST_DISPUTES:
                # Ended by an earlier version while the dispute was still open: the plan follows Square again.
                del record["disputed"]
                await _alarm(ns, record, f"undisputed:{dispute_id}",
                             "%s: the plan was ended by chargeback %s before it was lost and now follows Square "
                             "again, but subscription %s was cancelled then, so it runs only to its paid-through "
                             "date; tell the customer or restart it in Square",
                             ns, dispute_id, record.get("subscription_id"))
            if record != before:
                await _save(ns, record)
                await _sync_locked(ns)


async def _namespaces_for(event: dict[str, Any]) -> list[tuple[str, str | None]]:
    """(namespace, payment id) pairs an event may be about. Other products' events match nothing."""
    thing = (event.get("data") or {}).get("object") or {}
    records = await _load()
    payment, sub, invoice, refund = (thing.get(k) for k in ("payment", "subscription", "invoice", "refund"))
    if refund and refund.get("payment_id"):
        return [(n, None) for n, *_ in await _paid_by(refund["payment_id"], records)]
    if payment:
        return [(n, payment.get("id")) for n, r in records.items()
                if any(c["order_id"] == payment.get("order_id") for c in _checkouts(r))]
    if sub:
        return [(n, None) for n, r in records.items() if r.get("subscription_id") == sub.get("id") or any(
                not p.get("subscription_id") and p.get("customer_id") == sub.get("customer_id") for p in _purchases(r))]
    if invoice and invoice.get("subscription_id"):
        return [(n, None) for n, r in records.items() if r.get("subscription_id") == invoice["subscription_id"]]
    return []


async def handle_event(event: dict[str, Any]) -> None:
    dispute = ((event.get("data") or {}).get("object") or {}).get("dispute") or {}
    if dispute.get("id"):
        return await _chargeback((await _square("GET", f"/v2/disputes/{dispute['id']}"))["dispute"])
    for ns, payment_id in await _namespaces_for(event):
        await sync(ns, payment_id)


async def sweep() -> None:
    """Catch whatever no webhook told us, and close old checkout pages: all unpaid ones once sales are closed."""
    closing = not sales_open()
    try:
        await _sweep_disputes()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Billing: disputes not checked: %s", exc)
    for ns, record in (await _load()).items():
        unfound = any(not p.get("subscription_id") for p in _purchases(record))
        if not _checkouts(record) and record.get("state") not in (*LIVE, "unpaid") and not unfound:
            continue
        try:
            async with lock(ns):
                now = await _sync_locked(ns)
                if now and now.get("pending") and (
                        closing or time.time() - now["pending"]["asked_at"] > REUSE_SECONDS):
                    closed = await _close_link(ns, now)
                    await (_sync_locked(ns) if closed.get("pending") else _save(ns, closed))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Billing: %s not checked: %s", ns, exc)


async def _sweep_disputes() -> None:
    """Chargebacks whose webhook was lost."""
    s = settings()
    query: dict[str, str] = {"location_id": s.location} if s else {}
    while True:
        page = await _square("GET", "/v2/disputes?" + urlencode(query))
        for d in page.get("disputes") or []:
            if d["id"] in _disputes_done:
                continue
            try:
                await _chargeback(d)
                if d.get("state") in (*LOST_DISPUTES, *SETTLED_DISPUTES):   # open ones are read again
                    _disputes_done.add(d["id"])
            except Exception as exc:  # noqa: BLE001
                logger.warning("Billing: dispute %s not checked: %s", d["id"], exc)
        if not page.get("cursor"):
            return
        query["cursor"] = page["cursor"]


async def run_sweep_loop() -> None:
    while True:
        try:
            if settings():
                await sweep()
        except Exception:
            logger.exception("Billing sweep failed; will retry")
        await asyncio.sleep(SWEEP_SECONDS)
