"""
SQLAlchemy ORM models for Etch.

Tables:
  - etch_proofs: Legacy proof storage (v1/proof API)
  - etch_namespaces: Multi-tenant namespace isolation
  - etch_api_keys: API key authentication
  - etch_records: SoR record entries (v1/records API)
  - etch_assent_documents, etch_billing, etch_billing_payments: plans, approval counts, Square checkout
"""
from __future__ import annotations

import secrets
from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Legacy (v1/proof) — kept for backward compatibility
# ---------------------------------------------------------------------------

class ProofRecord(Base):
    """Persistent storage for Etch content proofs (legacy)."""

    __tablename__ = "etch_proofs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    leaf_index = Column(Integer, nullable=False, unique=True)
    leaf_hash = Column(String(64), nullable=False)
    mmr_root = Column(String(64), nullable=False)
    leaf_count = Column(Integer, nullable=False)
    payload_hash = Column(String(64), nullable=False)
    action_type = Column(String(50), nullable=False, default="content_proof")
    content_hash = Column(String(64), nullable=False, index=True)
    label = Column(String(200), nullable=True)
    owner = Column(String(200), nullable=True)
    proof_json = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    created_at_exact = Column(Float, nullable=True)
    # Exact preimage of payload_hash (chain.canonical_payload). Binds the proof to content_hash.
    payload_json = Column(Text, nullable=True)

    __table_args__ = (
        Index("idx_etch_leaf_index", "leaf_index", unique=True),
        Index("idx_etch_content_hash", "content_hash"),
        Index("idx_etch_owner", "owner"),
    )


# ---------------------------------------------------------------------------
# SoR primitives (v1/records)
# ---------------------------------------------------------------------------

class Namespace(Base):
    """Tenant namespace — each gets an isolated chain."""

    __tablename__ = "etch_namespaces"

    id = Column(Integer, primary_key=True, autoincrement=True)
    namespace_id = Column(String(64), nullable=False, unique=True, index=True)  # ns_acme_corp
    name = Column(String(200), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    # Set only by a Square payment (etch.billing) or the operator (etch-billing CLI). NULL means "free".
    plan = Column(String(32), nullable=True)
    # Operator override of the plan's monthly Assent approvals; NULL means the plan's own number.
    approval_allowance = Column(Integer, nullable=True)


class ApiKey(Base):
    """API key scoped to a namespace."""

    __tablename__ = "etch_api_keys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key_hash = Column(String(64), nullable=False, unique=True, index=True)  # SHA-256 of raw key
    key_prefix = Column(String(20), nullable=False)  # etch_live_sk_abc... (first 20 chars for display)
    namespace_id = Column(String(64), nullable=False, index=True)
    mode = Column(String(10), nullable=False, default="live")  # live | test
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    @staticmethod
    def generate(namespace_id: str, mode: str = "live") -> tuple[str, str]:
        """Generate a new API key. Returns (raw_key, key_hash)."""
        token = secrets.token_hex(24)  # 48 hex chars
        raw_key = f"etch_{mode}_sk_{token}"
        key_hash = _hash_key(raw_key)
        return raw_key, key_hash


class RecordEntry(Base):
    """SoR record entry — one per record commit."""

    __tablename__ = "etch_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    record_id = Column(String(32), nullable=False, unique=True, index=True)  # rec_2xK9mQ4vB7nP
    namespace_id = Column(String(64), nullable=False, index=True)

    # Chain commitments
    leaf_index = Column(Integer, nullable=False)
    leaf_hash = Column(String(64), nullable=False)
    mmr_root = Column(String(64), nullable=False)
    chain_depth = Column(Integer, nullable=False)
    payload_hash = Column(String(64), nullable=False)

    # Record identity
    record_type = Column(String(200), nullable=True, index=True)  # salesforce.opportunity
    external_id = Column(String(200), nullable=True, index=True)  # 0065g00000XYZ
    record_hash = Column(String(64), nullable=False, index=True)  # SHA-256 of record.data

    # Metadata (stored, not hashed)
    metadata_json = Column(Text, nullable=True)  # JSON: actor, source, action, etc.

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    created_at_exact = Column(Float, nullable=True)
    # Exact preimage of payload_hash (chain.canonical_payload). Binds the proof to record_hash.
    payload_json = Column(Text, nullable=True)

    __table_args__ = (
        Index("idx_records_ns_type", "namespace_id", "record_type"),
        Index("idx_records_ns_ext", "namespace_id", "external_id"),
        Index("idx_records_ns_leaf", "namespace_id", "leaf_index"),
        # Serves the if_changed lookup: newest record for (namespace, external_id).
        # Without leaf_index in the index, Postgres abandons idx_records_ns_ext for a
        # backward scan of idx_records_ns_leaf and filters — cheap while an external ID
        # is near the chain head, linear in the gap once it stops changing. Ascending is
        # deliberate: the leading columns are equality-constrained, so a backward scan
        # satisfies ORDER BY leaf_index DESC, and ASC stays portable to SQLite.
        Index("idx_records_ns_ext_leaf", "namespace_id", "external_id", "leaf_index"),
    )


# ---------------------------------------------------------------------------
# Accounts and billing
# ---------------------------------------------------------------------------

class AssentDocument(Base):
    """
    An Assent document a namespace key started. Its finalize is one approval, counted in
    finalized_month (UTC, 2026-12). Anonymous documents have no row.
    """

    __tablename__ = "etch_assent_documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(String(128), nullable=False, unique=True)
    namespace_id = Column(String(64), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    finalized_month = Column(String(7), nullable=True)

    __table_args__ = (Index("idx_assent_docs_ns_month", "namespace_id", "finalized_month"),)


class BillingAccount(Base):
    """What Square told us about one namespace's checkout and subscription (etch.billing). Never card data."""

    __tablename__ = "etch_billing"

    id = Column(Integer, primary_key=True, autoincrement=True)
    namespace_id = Column(String(64), nullable=False, unique=True)
    record_json = Column(Text, nullable=False)


class BillingPayment(Base):
    """A Square payment counted for a namespace. The unique payment_id makes a repeated event count once."""

    __tablename__ = "etch_billing_payments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    payment_id = Column(String(64), nullable=False, unique=True)
    namespace_id = Column(String(64), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class BillingAlarm(Base):
    """
    Something an operator must look at in Square (etch.billing _alarm), once per namespace and key. `etch-billing
    alarms` lists those not yet sent and marks them sent, so none is lost with the container's log and none repeats.
    """

    __tablename__ = "etch_billing_alarms"
    __table_args__ = (UniqueConstraint("namespace_id", "key", name="uq_billing_alarm"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    namespace_id = Column(String(64), nullable=False)
    key = Column(String(160), nullable=False)
    message = Column(Text, nullable=False)   # namespace, Square ids, amounts; never customer data
    raised_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    sent_at = Column(DateTime, nullable=True, index=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _hash_key(raw_key: str) -> str:
    import hashlib
    return hashlib.sha256(raw_key.encode()).hexdigest()


def generate_record_id() -> str:
    """Generate a unique record ID like rec_2xK9mQ4vB7nP."""
    token = secrets.token_urlsafe(9)  # 12 chars base64
    return f"rec_{token}"
