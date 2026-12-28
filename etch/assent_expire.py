"""Delete Assent ciphertext 30 days after upload.

Only the document store is touched: the chain, its receipts and the stored events stay, so a
signed PDF still verifies after its ciphertext is gone. Run it daily
(``deploy/etch-assent-expire.timer``)::

    python -m etch.assent_expire [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

from . import assent_docs_api

logger = logging.getLogger(__name__)

RETENTION_DAYS = 30
_DAY = 86400


def _uploaded_at(doc: Path) -> float:
    # The token sidecar is written once, at POST; the ciphertext's own mtime moves when the signed
    # copy is PUT back. Counting from the sidecar keeps the clock at upload time.
    token = assent_docs_api._token_path(doc.name)
    return (token if token.is_file() else doc).stat().st_mtime


def expire_documents(*, now: float | None = None, days: int = RETENTION_DAYS, dry_run: bool = False) -> list[str]:
    """Delete every document uploaded more than ``days`` ago, with its token. Returns the deleted ids.

    Leftover ``.token`` and ``.partial`` files older than the cutoff go too, so nothing outlives it.
    """
    doc_dir = assent_docs_api.DOC_DIR
    if not doc_dir.is_dir():
        return []
    cutoff = (time.time() if now is None else now) - days * _DAY
    expired: list[str] = []
    for path in sorted(doc_dir.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue
        try:
            if path.suffix:  # .token / .partial: removed with their document, or here once orphaned
                if path.with_suffix("").exists() or path.stat().st_mtime >= cutoff:
                    continue
                logger.info(f"[Etch] {'would remove' if dry_run else 'removing'} leftover {path.name}")
                if not dry_run:
                    path.unlink(missing_ok=True)
                continue
            if _uploaded_at(path) >= cutoff:
                continue
            if not dry_run:
                path.unlink(missing_ok=True)
            expired.append(path.name)
            if not dry_run:  # a token left here is swept as an orphan next run
                assent_docs_api._token_path(path.name).unlink(missing_ok=True)
        except OSError as exc:  # one unreadable file must not stop the sweep
            logger.warning(f"[Etch] could not expire {path.name}: {exc}")
    return expired


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="list what would be deleted, delete nothing")
    parser.add_argument("--days", type=int, default=RETENTION_DAYS, help="retention in days")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    expired = expire_documents(days=args.days, dry_run=args.dry_run)
    verb = "would delete" if args.dry_run else "deleted"
    print(f"{verb} {len(expired)} document(s) older than {args.days} days from {assent_docs_api.DOC_DIR}")


if __name__ == "__main__":
    main()
