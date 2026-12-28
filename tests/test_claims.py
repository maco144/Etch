"""Pages and docs say what an Etch proof shows, and make no legal claim counsel hasn't reviewed.

A proof is the server's own prev_root plus the leaf, and Etch publishes no root elsewhere, so checking it
shows Etch's records agree, not that Etch can't have rewritten them. The structure is a linear hash chain.
"""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent

FORBIDDEN = {
    "e-signature statute or signature level": re.compile(r"\b(ESIGN|UETA|eIDAS)\b", re.IGNORECASE),
    "the chain is not a Merkle tree or MMR": re.compile(r"Merkle (Mountain|chain|MMR)|\bMMR\b"),
    "a proof only shows Etch's records agree": re.compile(
        r"without (talking to|trusting|contacting) (Etch|us)\b|vendor shutdown|no server trust"
        r"|even if we disappear|no vendor to trust|verifiable by anyone,? forever",
        re.IGNORECASE,
    ),
}


def _tracked_text_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    files = []
    for name in out.decode().split("\0"):
        path = ROOT / name
        if not name or path == Path(__file__) or not path.is_file():
            continue
        try:
            path.read_text(encoding="utf-8")
        except UnicodeDecodeError:  # fonts, images
            continue
        files.append(path)
    return files


@pytest.mark.parametrize("reason", FORBIDDEN)
def test_no_claim_counsel_has_not_reviewed(reason):
    pattern = FORBIDDEN[reason]
    hits = [
        f"{path.relative_to(ROOT)}:{n}: {m.group(0)}"
        for path in _tracked_text_files()
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        for m in [pattern.search(line)]
        if m
    ]
    assert not hits, f"{reason}:\n" + "\n".join(hits)
