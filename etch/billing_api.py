"""
Namespace account: plan, Assent approvals this month, and (when switched on) Square checkout.

    GET  /v1/account             — plan, allowance, approvals used; billing state
    POST /v1/account/checkout    — Square hosted checkout link (404 unless sales are open)
    POST /v1/account/cancel      — stop renewing (404 unless billing is set up)
    POST /v1/billing/square      — Square webhook (404 unless billing is set up)

Nothing here takes a plan or an allowance from the caller: only Square (via etch.billing)
or the operator (etch-billing CLI) change those.
"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from . import billing, plans
from .auth import AuthContext, require_auth

logger = logging.getLogger(__name__)

billing_router = APIRouter(tags=["Account"])


def _need_billing() -> None:
    if billing.settings() is None:
        raise HTTPException(status_code=404, detail="Not Found")


@billing_router.get("/v1/account", summary="Plan and Assent approvals for this namespace")
async def get_account(auth: AuthContext = Depends(require_auth)) -> dict:
    return {"namespace": auth.namespace_name, **await plans.account_summary(auth.namespace_id),
            "billing": await billing.summary(auth.namespace_id)}


@billing_router.post("/v1/account/checkout", summary="Start a Square hosted checkout")
async def start_checkout(auth: AuthContext = Depends(require_auth)) -> dict:
    if not billing.sales_open():
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        url = await billing.checkout(auth.namespace_id)
    except billing.AlreadyPaid:
        raise HTTPException(status_code=409, detail="This namespace already has the paid plan")
    except billing.SquareError as exc:
        logger.warning("Billing: checkout for %s failed: %s", auth.namespace_id, exc)
        raise HTTPException(status_code=502, detail="Square could not be reached; try again")
    return {"url": url, "statement_note": billing.STATEMENT_NOTE}


@billing_router.post("/v1/account/cancel", summary="Stop renewing the paid plan")
async def cancel(auth: AuthContext = Depends(require_auth)) -> dict:
    _need_billing()
    try:
        await billing.cancel(auth.namespace_id)
    except billing.SquareError as exc:
        logger.warning("Billing: cancel for %s failed: %s", auth.namespace_id, exc)
        raise HTTPException(status_code=502, detail="Square could not be reached; try again")
    return await billing.summary(auth.namespace_id)


@billing_router.post("/v1/billing/square", include_in_schema=False)
async def square_webhook(request: Request) -> dict:
    _need_billing()
    body = await request.body()
    if not billing.signed_by_square(body, request.headers.get("x-square-hmacsha256-signature", "")):
        raise HTTPException(status_code=403, detail="Bad signature")
    try:
        event = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Not JSON")
    try:
        await billing.handle_event(event if isinstance(event, dict) else {})
    except billing.SquareError as exc:
        # Square retries a failed delivery, and the sweep catches what it doesn't.
        logger.warning("Billing: event %s not handled: %s", event.get("event_id"), exc)
        raise HTTPException(status_code=503, detail="Square could not be read")
    return {"ok": True}
