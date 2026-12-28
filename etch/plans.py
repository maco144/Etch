"""
Plans and Assent approval counts for namespaces.

A namespace key may be sent on ``POST /v1/assent/stamp``. A document started with one
belongs to that namespace; when it is finalized, that counts as one completed approval
in the namespace's current UTC month. Without a key Assent works as it always has.
Verification is never counted or limited.

A namespace's plan changes only through a Square payment (:mod:`etch.billing`) or the
operator (``etch-billing set-plan``). No API lets a customer set their own plan.
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select, update

from .db import get_session
from .models import AssentDocument, AssentUsage, Namespace

# The one place prices and allowances live. PLACEHOLDERS until Alex sets them.
PLANS: dict[str, dict] = {
    "free": {"name": "Free", "approvals_per_month": 10, "price_cents": None},
    "pro": {"name": "Pro", "approvals_per_month": 500, "price_cents": 1900},  # US cents per month
}
PAID_PLAN = "pro"
DEFAULT_PLAN = "free"


def current_month() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def allowance_of(namespace: Namespace) -> int:
    if namespace.approval_allowance is not None:
        return namespace.approval_allowance
    return PLANS.get(namespace.plan or DEFAULT_PLAN, PLANS[DEFAULT_PLAN])["approvals_per_month"]


async def approvals_used(session, namespace_id: str, month: str | None = None) -> int:
    used = await session.scalar(select(AssentUsage.approvals).where(
        AssentUsage.namespace_id == namespace_id, AssentUsage.month == (month or current_month())))
    return used or 0


async def account_summary(namespace_id: str) -> dict:
    async with get_session() as session:
        ns = await session.scalar(select(Namespace).where(Namespace.namespace_id == namespace_id))
        if ns is None:
            raise LookupError(f"no namespace {namespace_id}")
        used = await approvals_used(session, namespace_id)
    plan = ns.plan or DEFAULT_PLAN
    return {"plan": plan, "approvals_per_month": allowance_of(ns), "approvals_this_month": used,
            "month": current_month()}


async def has_allowance_left(namespace_id: str) -> bool:
    """Room for one more approval this month. Documents still in flight are not reserved."""
    async with get_session() as session:
        ns = await session.scalar(select(Namespace).where(Namespace.namespace_id == namespace_id))
        return ns is not None and await approvals_used(session, namespace_id) < allowance_of(ns)


async def claim_document(document_id: str, namespace_id: str) -> None:
    async with get_session() as session:
        session.add(AssentDocument(document_id=document_id, namespace_id=namespace_id))


async def count_approval(document_id: str) -> str | None:
    """Count a finalized document against its namespace, if one started it. Returns that namespace."""
    month = current_month()
    async with get_session() as session:
        ns_id = await session.scalar(select(AssentDocument.namespace_id).where(
            AssentDocument.document_id == document_id))
        if ns_id is None:
            return None
        bumped = await session.execute(update(AssentUsage).where(
            AssentUsage.namespace_id == ns_id, AssentUsage.month == month,
        ).values(approvals=AssentUsage.approvals + 1))
        if not bumped.rowcount:
            session.add(AssentUsage(namespace_id=ns_id, month=month, approvals=1))
    return ns_id


async def set_plan(namespace_id: str, plan: str) -> None:
    """Change a namespace's plan. Called by etch.billing after Square says so, or by the operator."""
    if plan not in PLANS:
        raise ValueError(f"unknown plan {plan!r}; one of {sorted(PLANS)}")
    await _update_namespace(namespace_id, plan=plan)


async def set_allowance(namespace_id: str, approvals: int | None) -> None:
    """Operator only: a namespace's own monthly approvals, or None for its plan's."""
    await _update_namespace(namespace_id, approval_allowance=approvals)


async def _update_namespace(namespace_id: str, **values) -> None:
    async with get_session() as session:
        done = await session.execute(update(Namespace).where(Namespace.namespace_id == namespace_id).values(**values))
        if not done.rowcount:
            raise LookupError(f"no namespace {namespace_id}")


def main(argv: list[str] | None = None) -> None:
    """etch-billing: the operator's way to see or set a namespace's plan. Runs against ETCH_DATABASE_URL."""
    import argparse
    import asyncio
    import json

    p = argparse.ArgumentParser(prog="etch-billing", description=main.__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show").add_argument("namespace_id")
    sp = sub.add_parser("set-plan")
    sp.add_argument("namespace_id")
    sp.add_argument("plan", choices=sorted(PLANS))
    sa = sub.add_parser("set-allowance", help="approvals per month, or 'plan' for the plan's own number")
    sa.add_argument("namespace_id")
    sa.add_argument("approvals")
    args = p.parse_args(argv)

    async def run() -> None:
        from .db import create_tables
        await create_tables()
        if args.cmd == "set-plan":
            await set_plan(args.namespace_id, args.plan)
        elif args.cmd == "set-allowance":
            await set_allowance(args.namespace_id, None if args.approvals == "plan" else int(args.approvals))
        print(json.dumps(await account_summary(args.namespace_id)))

    asyncio.run(run())
