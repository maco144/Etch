"""
Linear hash-chain audit log. Not a Merkle tree: ``mmr_root`` is a historical field name for the running root.

Provides tamper-evident sequential logging where each entry commits to
all previous entries via a hash chain. Any tampering with a historical
entry invalidates all subsequent entries.

Usage::

    chain = AuditChain()
    entry = chain.append(action_type="content_proof", payload={"content_hash": "a3f1..."})
    # entry.leaf_hash, entry.mmr_root, entry.leaf_index
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class ChainEntry:
    leaf_index: int
    leaf_hash: str       # SHA-256 of (prev_root + action_type + payload_hash + timestamp)
    mmr_root: str        # SHA-256 of all leaf hashes up to this point (running root)
    payload_hash: str    # SHA-256 of the serialized payload
    action_type: str
    specialist: str
    agent_id: str
    created_at: float
    # The exact string payload_hash was computed over. Persist it: it is the only way a verifier can
    # get from payload_hash back to the content hash, because the payload includes fields (registered_at)
    # that appear nowhere else.
    payload_json: str = ""


@dataclass
class InclusionProof:
    """
    Compact proof that a ChainEntry was included at a specific position.

    The chain is a hash chain (not a tree), so inclusion is proven by the
    predecessor root: any verifier who independently computes
       leaf_hash = SHA256(prev_root : action : payload_hash : timestamp)
       mmr_root  = SHA256(prev_root : leaf_hash)
    and gets the same values can be confident the entry is authentic.
    """
    leaf_index: int
    leaf_hash: str
    mmr_root: str
    prev_root: str
    action_type: str
    payload_hash: str
    timestamp: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "leaf_index": self.leaf_index,
            "leaf_hash": self.leaf_hash,
            "mmr_root": self.mmr_root,
            "prev_root": self.prev_root,
            "action_type": self.action_type,
            "payload_hash": self.payload_hash,
            "timestamp": self.timestamp,
        }


def canonical_payload(payload: dict[str, Any]) -> str:
    """The serialization every chain payload is hashed over. Changing it breaks every stored payload_hash."""
    return json.dumps(payload, sort_keys=True, default=str)


def verify_payload_binding(payload_json: str, payload_hash: str) -> dict[str, Any] | None:
    """Return the decoded payload if ``payload_json`` is a JSON object and the preimage of ``payload_hash``, else None.

    With this, a proof covers the content itself: the leaf commits to payload_hash, payload_hash to
    payload_json, and payload_json names the content hash (``record_hash`` / ``content_hash``)."""
    try:
        if hashlib.sha256(payload_json.encode()).hexdigest() != payload_hash:
            return None
        payload = json.loads(payload_json)
    except ValueError:  # proofs arrive from callers: lone surrogates, or a preimage that isn't JSON
        return None
    return payload if isinstance(payload, dict) else None


# Published with every record_commit proof. Steps 1-2 bind the content; 3-4 place the leaf in the chain.
RECORD_COMMIT_VERIFICATION_STEPS = [
    "payload_hash = SHA256(payload_json)  -- payload_json exactly as returned, byte for byte",
    "JSON.parse(payload_json).record_hash == SHA256 of your content",
    "leaf_hash = SHA256(prev_root + ':' + 'record_commit' + ':' + payload_hash + ':' + timestamp)",
    "mmr_root = SHA256(prev_root + ':' + leaf_hash)",
]


def verify_inclusion_proof(proof: InclusionProof) -> bool:
    """
    Recompute an InclusionProof's hashes. Shows the server's records agree, not that it never rewrote them.

    Returns True if the proof is internally consistent (leaf_hash and
    mmr_root recompute correctly from prev_root + content + timestamp).
    The caller should additionally verify that proof.mmr_root matches a
    trusted chain root obtained out-of-band.
    """
    expected_leaf = hashlib.sha256(
        f"{proof.prev_root}:{proof.action_type}:{proof.payload_hash}:{proof.timestamp}".encode()
    ).hexdigest()
    if expected_leaf != proof.leaf_hash:
        return False
    expected_root = hashlib.sha256(f"{proof.prev_root}:{proof.leaf_hash}".encode()).hexdigest()
    return expected_root == proof.mmr_root


class AuditChain:
    """
    Thread-safe in-memory audit hash chain with persistence hooks.

    The chain guarantees: if any historical entry is modified,
    all subsequent leaf_hash values will not match their expected values.

    For persistence, register a `persist_hook` that will be called
    synchronously after each append.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._leaf_count: int = 0
        self._current_root: str = "0" * 64  # Genesis root (64 zero hex chars)
        self._persist_hook = None
        self._entries: list = []   # in-memory list for proof generation
        self._base: int = 0        # leaf_index of _entries[0]; nonzero after restore()

    def restore(self, leaf_count: int, root: str) -> None:
        """Continue a persisted chain: the next append gets ``leaf_count`` and chains from ``root``.

        Only on a fresh chain. Leaves before the restore aren't held in memory, so ``generate_proof``
        returns None for them; callers rebuild those proofs from storage."""
        with self._lock:
            if self._leaf_count or self._entries:
                raise RuntimeError("restore() on a chain that already has leaves")
            self._leaf_count = self._base = leaf_count
            self._current_root = root

    def set_persist_hook(self, hook) -> None:
        """Register a coroutine function hook(entry: ChainEntry) for persistence."""
        self._persist_hook = hook

    def append(
        self,
        action_type: str,
        payload: dict[str, Any],
        specialist: str = "",
        agent_id: str = "",
    ) -> ChainEntry:
        """
        Append a new entry to the chain. Thread-safe.

        Returns the ChainEntry with all computed hashes.
        """
        with self._lock:
            now = time.time()
            payload_str = canonical_payload(payload)
            payload_hash = hashlib.sha256(payload_str.encode()).hexdigest()

            # leaf_hash commits to: previous root + action + payload + timestamp
            leaf_content = f"{self._current_root}:{action_type}:{payload_hash}:{now}"
            leaf_hash = hashlib.sha256(leaf_content.encode()).hexdigest()

            # New root commits to: previous root + new leaf
            new_root = hashlib.sha256(f"{self._current_root}:{leaf_hash}".encode()).hexdigest()

            entry = ChainEntry(
                leaf_index=self._leaf_count,
                leaf_hash=leaf_hash,
                mmr_root=new_root,
                payload_hash=payload_hash,
                action_type=action_type,
                specialist=specialist,
                agent_id=agent_id,
                created_at=now,
                payload_json=payload_str,
            )
            self._entries.append((entry, self._current_root))  # (entry, prev_root)

            self._leaf_count += 1
            self._current_root = new_root

            hook = self._persist_hook

        # Call the persist hook outside the lock to avoid deadlocks
        if hook is not None:
            try:
                hook(entry)
            except Exception:
                # Must never crash the chain, but a leaf with no stored row has to leave a trace.
                logger.exception(f"[Etch] persist hook failed for leaf {entry.leaf_index}")

        return entry

    def rollback(self, entry: ChainEntry) -> None:
        """Take back ``entry``, the last leaf, when its row could not be saved.

        A leaf with no stored row still moves the root, so the next stored leaf would chain from a root
        nothing on disk holds. Only the last leaf can go: anything after it already commits to it."""
        with self._lock:
            if not self._entries or self._entries[-1][0] is not entry:
                raise RuntimeError(f"rollback of leaf {entry.leaf_index}, which is not the last leaf")
            _, self._current_root = self._entries.pop()
            self._leaf_count -= 1

    @contextmanager
    def rollback_on_failure(self, entry: ChainEntry) -> Iterator[None]:
        """Take ``entry`` back if the block saving its row raises, cancellation included, then re-raise.

        Hold the namespace's ``ChainManager.write_lock`` from append to save, so ``entry`` is still the
        last leaf when it has to go."""
        try:
            yield
        except BaseException:
            self.rollback(entry)
            raise

    def current_root(self) -> str:
        """Return the current chain root (read-only)."""
        with self._lock:
            return self._current_root

    def leaf_count(self) -> int:
        """Return the current number of entries."""
        with self._lock:
            return self._leaf_count

    def generate_proof(self, leaf_index: int) -> InclusionProof | None:
        """
        Generate an InclusionProof for the entry at leaf_index.
        Returns None if the index is out of range.
        The proof can be verified offline with verify_inclusion_proof().
        """
        with self._lock:
            i = leaf_index - self._base
            if i < 0 or i >= len(self._entries):
                return None
            entry, prev_root = self._entries[i]
        return InclusionProof(
            leaf_index=entry.leaf_index,
            leaf_hash=entry.leaf_hash,
            mmr_root=entry.mmr_root,
            prev_root=prev_root,
            action_type=entry.action_type,
            payload_hash=entry.payload_hash,
            timestamp=entry.created_at,
        )

    def verify_entry(self, entry: ChainEntry, prev_root: str) -> bool:
        """
        Verify that an entry is consistent with a known previous root.
        """
        expected_leaf_content = f"{prev_root}:{entry.action_type}:{entry.payload_hash}:{entry.created_at}"
        expected_leaf_hash = hashlib.sha256(expected_leaf_content.encode()).hexdigest()
        if entry.leaf_hash != expected_leaf_hash:
            return False
        expected_root = hashlib.sha256(f"{prev_root}:{entry.leaf_hash}".encode()).hexdigest()
        return entry.mmr_root == expected_root


# ---------------------------------------------------------------------------
# Global singleton chain
# ---------------------------------------------------------------------------

_global_chain: AuditChain | None = None


def get_chain() -> AuditChain:
    """Get or create the global audit chain singleton."""
    global _global_chain
    if _global_chain is None:
        _global_chain = AuditChain()
    return _global_chain


def log_event(
    action_type: str,
    payload: dict[str, Any],
    specialist: str = "",
    agent_id: str = "",
) -> ChainEntry:
    """
    Append an event to the global audit chain.

    This is the primary public API for audit logging.
    """
    return get_chain().append(
        action_type=action_type,
        payload=payload,
        specialist=specialist,
        agent_id=agent_id,
    )
