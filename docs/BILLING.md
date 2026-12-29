# Billing: plans, approvals and Square checkout

Etch counts completed Assent approvals per namespace and gives each namespace a plan with a monthly allowance
(`etch/plans.py`). It can sell the paid plan through Square's hosted checkout (`etch/billing.py`). **Square is off
until every setting below is there.** Off, Etch behaves as before: no prices, no checkout, no webhook route, no sweep.
Anonymous Assent and all verification are never counted or charged.

## What counts

A document whose first `POST /v1/assent/stamp` carries a namespace key belongs to that namespace. When it gets its
`finalized` event (from anyone), that is one approval in the namespace's UTC month. A keyed document that is not
finished yet holds one approval for up to 30 days, so a namespace can't start more than its allowance and finish
them all. When approvals this month plus held documents reach the allowance, a new keyed document gets `402`;
documents already started can still finish. `GET /v1/account` shows the
plan, the allowance and the count.

Plans and prices live only in `PLANS` in `etch/plans.py`: Free is 10 approvals a month; Pro is 500 approvals a
month for 19 US dollars a month. While sales are closed nothing shows a price or a buy button.

A customer can never set their own plan. Only a Square payment (through `billing.sync`) or the operator can:

```bash
etch-billing show <namespace_id>
etch-billing set-plan <namespace_id> pro|free
etch-billing set-allowance <namespace_id> <approvals per month | plan>
etch-billing attach-subscription <namespace_id> <subscription_id>   # a lost subscription, found by hand
```

A plan the operator sets stays until Square reports a change (a payment, a lapse, a refund).

## Settings Alex fills in

| Setting | What |
|---|---|
| `SQUARE_ENVIRONMENT` | `sandbox` or `production`. No default: unset means off |
| `SQUARE_ACCESS_TOKEN` | Access token of the shared Rising Sun Square account |
| `SQUARE_LOCATION_ID` | Location the checkout sells from |
| `SQUARE_WEBHOOK_KEY` | Signature key of the webhook subscription |
| `SQUARE_WEBHOOK_URL` | Exactly as registered with Square, e.g. `https://etch.locker/v1/billing/square` |
| `SQUARE_PLAN_VARIATION` | Subscription plan variation id for the paid plan, monthly. Etch only, as subscriptions need one |
| `ETCH_SALES_OPEN` | `1` to allow new checkouts. The sales switch (below) |
| `ETCH_PUBLIC_URL` | Where checkout returns to. Default `https://etch.locker` |

Webhook events to subscribe: `payment.created`, `payment.updated`, `subscription.created`, `subscription.updated`,
`invoice.payment_made`, `invoice.scheduled_charge_failed`, `invoice.updated`, `refund.created`, `refund.updated`,
`dispute.created`, `dispute.state.changed`.

How it stays safe:

- Hosted checkout only: the customer pays on Square's page, so card data never reaches Etch.
- A webhook only says what to look up. Etch checks `x-square-hmacsha256-signature`, then reads the payment,
  subscription and newest invoice back from Square. An hourly sweep catches lost webhooks.
- The Square account is shared by all Rising Sun products. A payment is Etch's only if its order id is one Etch saved
  when it opened the checkout; any other payment, subscription or refund is ignored without error. Payments also
  carry the note `Etch account <namespace_id>` for people reading the dashboard, but the note decides nothing: Square
  may leave it off, and anyone can type it.
- A payment id counts once (unique key on `etch_billing_payments.payment_id`), so repeated, late and out-of-order
  events change nothing.
- A payment counts only if its amount and currency are exactly the price Etch asked for when it opened that
  checkout. Any other amount gives nothing, lets that checkout go so the customer can buy again, and raises an
  alarm: refund it in Square. Etch looks for the subscription it started at every sweep and cancels it when found,
  with a second alarm naming it (refund whatever it charged).
- A refund is judged on the newest paid period: the newest paid invoice of the subscription, or the first payment
  if no renewal has been paid since. A full refund of that period ends the paid plan and stops renewal. A refund of
  an older period changes nothing. **A partial refund changes nothing:** the plan stays and renews; to end it as
  well, cancel it (or refund in full).
- A renewal that fails keeps the plan for 14 days, then ends it.
- An unpaid checkout page is closed after an hour (by the next checkout, or the hourly sweep); it is handed out
  again only while at least 10 minutes are left. A closed page stays
  watched for 3 days, and longer while a payment on it is going through (say, a page
  left open in the customer's browser when a newer checkout replaced it). Such a payment gives the plan like any
  other and closes the newer page. If the plan is already on by then, it gives nothing and raises an alarm: refund it
  in Square. Etch cancels the subscription it started, as above.
- A chargeback (a dispute on a payment for the namespace: its first payment, or a renewal matched by order to its
  subscription's invoices) goes by the dispute's state in Square:
  - open (`EVIDENCE_REQUIRED`, `PROCESSING`, `INQUIRY_*`): an alarm with the answer-by date (`due_at`). The plan
    stays on and the subscription keeps renewing. Answer it in Square.
  - `LOST` or `ACCEPTED`: an alarm, the paid plan ends at once (`billing.state: disputed`) and the subscription is
    cancelled. Buying again later gives a new plan as usual.
  - `WON` or `INQUIRY_CLOSED`: nothing changes.

  A dispute on an earlier purchase's payment, its first one or a renewal of its subscription (kept in the record's
  `old_subscriptions` once the namespace buys again), raises its alarms but leaves the plan of a newer purchase
  alone. A renewal of a stray's subscription (a payment that gave no plan) is treated the same way. A namespace an earlier version ended for a dispute still
  open follows Square again at the next sweep, with an alarm: Etch cancelled its subscription then, so the plan runs
  only to its paid-through date unless you restart it in Square. The sweep lists Square's disputes and reads open ones again every hour, so a lost webhook is
  caught within the hour.
- A paid checkout whose subscription Etch can't find keeps the plan for as long as it stays unfound, since Square
  may still be charging the card, and is looked for at every sweep. After 10 minutes it raises an alarm: find it in
  Square and run `etch-billing attach-subscription`, after which it is followed like any other. If the payment
  started no subscription at all, refund it, which ends the plan. The customer can cancel at any time: Etch says
  `ending` and keeps the plan on while the subscription stays unfound (Square may still be charging), raises an
  alarm for you to cancel it in Square, and cancels it itself as soon as it finds it. A new purchase on the
  namespace doesn't forget it: Etch keeps looking and cancels it when found, with an alarm to refund what it
  charged. Etch never guesses whose a subscription is (card 1326). It attaches or cancels one only when exactly
  one purchase could own it: no other purchase or checkout of the same Square customer that is still without its
  subscription and was asked for before it (open or cancelled, a stray, a checkout whose payment doesn't show yet
  or whose order Square can't answer), and it is the only subscription that purchase alone could own. A page closed
  with no payment seen owns only a subscription made before it closed, or up to 10 minutes after (one whose order
  Square can't show owns any, until it is set aside). Otherwise nothing
  changes at Square, the plans stay on, and one alarm names the subscription and every candidate: attach it by hand.
  While the only other candidates are pages with no payment seen, the alarm waits 10 minutes (it mostly settles by
  itself); candidates that paid alarm at once. Our records are read again after Square's last answer and the claim
  saved in one transaction.
- A checkout order Square can't show (an error, a timeout, `"order": null`) holds up nothing else: the namespace
  still syncs, cancels and follows its renewals, and the page still closes. After 10 minutes an alarm names the
  order; after a day it is set aside (kept in the record's `set_aside`, no longer watched or counted as anyone's)
  with a second alarm: look at it in Square, and if it was paid, refund it and cancel the subscription it started.
- A chargeback on a renewal of a subscription Etch hasn't found always raises an alarm when it could be ours: a
  purchase of that customer misses its subscription, or Square shows the payment renewed our plan. `LOST` or
  `ACCEPTED` ends the plan only if exactly one purchase of that customer misses its subscription and Square shows the
  payment renewed our plan; otherwise it is an alarm only, naming the candidates.
- Alarms are saved in the database (`etch_billing_alarms`), one per namespace and cause, and also logged at
  `CRITICAL` from the `etch.billing` logger as `Billing ALARM: …`. They name the namespace, Square ids (payment,
  dispute), amounts and Square's dispute reason, never customer data. Before opening sales, install
  `deploy/etch-billing-alarms.timer` (how: the top of its `.service`). Every 5 minutes it runs `etch-billing alarms`
  in the container, sends each alarm not yet sent through rising-services' `/opt/services/.alert.sh` (`alert_send`)
  and marks it sent (`etch-billing alarms --sent ID…`), so none is lost when a deploy recreates the container and
  none repeats. A check that can't run (container down, database unreachable, a hang) is an alarm too, once until it
  runs again; alarms raised meanwhile are sent when it does. Without that library it can't alert at all: the unit
  fails, visible only in `systemctl --failed`. Alarms raised before this table existed are only in the log and
  are not raised again, so run the old check once (`sudo systemctl start etch-billing-alarms`) before deploying
  the version that adds it. If `--sent` fails after a send, the ids sent wait in the state folder's `unmarked` and
  are marked at the next run, not sent again.
- `SQUARE_ENVIRONMENT=sandbox` is refused when `SQUARE_WEBHOOK_URL` or `ETCH_PUBLIC_URL` is on `etch.locker` or
  `assent.to` (any subdomain, case, port, trailing dot or look-alike dot), has a user part (`https://etch.locker@…`)
  or can't be read as a plain `http(s)://host` address, so sandbox can't run on the public site by accident.
- Checkout tells the buyer the card statement shows Rising Sun's Square business name, not Etch.

## Sandbox test

Run a staging copy (not on etch.locker or assent.to) with the sandbox token, location, a sandbox plan variation and
a sandbox webhook pointing at that copy, and `ETCH_SALES_OPEN=1`. Make a namespace with `bootstrap_namespace` and use
its key:

1. **Buy.** `POST /v1/account/checkout` → open the `url`, pay with Square's sandbox card `4111 1111 1111 1111`.
   `GET /v1/account` → `plan: pro`, `billing.state: active`.
2. **Renew.** Let the sandbox subscription reach its next billing date (or start one with a short cadence). The plan stays `pro`, and
   `billing.until` moves on.
3. **Fail.** Use the sandbox card that declines (`4000 0000 0000 0002`) for the next invoice. `billing.state:
   past_due` with a `pay_url`; after 14 days unpaid the plan is `free` and the subscription is cancelled.
4. **Cancel.** `POST /v1/account/cancel` → `state: ending`; the plan stays `pro` until `until`.
5. **Refund.** Refund the payment in the dashboard. Within a webhook (or the next sweep) the plan is `free`,
   `state: refunded`, and the subscription won't renew.

Also check that with every `SQUARE_*` setting removed, `/v1/account/checkout` and `/v1/billing/square` answer `404`
and `GET /v1/account` shows `billing: {"on_sale": false}` with no price.

## Opening and closing sales

- **Open:** all Square settings set, plus `ETCH_SALES_OPEN=1`. Restart Etch.
- **Close:** remove `ETCH_SALES_OPEN` (keep the Square settings). Restart. No new checkouts and no price shown. The
  sweep, which runs at start and then hourly, closes every unpaid checkout page at once instead of after an hour; a
  page paid just before it closed still gives the plan. Webhooks and the sweep keep following existing customers:
  renewals, failures, cancels and refunds.
- **Off entirely:** remove the Square settings. Paid namespaces keep their plan as last set; nothing follows Square.

## Going back a version while the Square settings are on the server

The billing records are JSON in `etch_billing` and `etch_billing_payments`; no table changes, so any version starts
on the same database. What happens depends on how far back:

- **To a version without billing** (before PR 19, e.g. `v0.4.0`): no webhook route, so Square's deliveries get `404`
  and are retried, then dropped; no sweep. Square keeps charging renewals, but no plan changes: refunds, failed
  renewals, cancels and chargebacks are not followed, and nobody can cancel from Etch. Coming forward again, the
  first sweep catches up on everything it can read back from Square, chargebacks included.
- **To PR 19 or card 1242's version** (billing without these checks): it ignores the fields it doesn't know.
  A namespace ended by a lost chargeback gets the paid plan back until the cancelled subscription's last paid day; a
  payment of the wrong amount that is still waiting counts and gives the plan; a subscription that isn't found
  stops being looked for after 31 days, and cancelling it answers `502`; there are no alarms; and the sandbox check
  misses the addresses above.
- **To the version before card 1326**: it guesses again ("closest to the payment") and ends a cancelled plan whose
  subscription is unfound after 31 days. A stray whose subscription was claimed but not yet cancelled (`stopping`
  in its record) is never cancelled by it: cancel that one in Square. Unpaid pages stay open 3 days again, and a
  checkout order Square can't show stops that namespace's sync until Square answers.

So before going back past this change with customers in Square, close sales (remove `ETCH_SALES_OPEN`), and if
going back past billing altogether, follow refunds and chargebacks in the Square dashboard by hand until you come
forward again.
