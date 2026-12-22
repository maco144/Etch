"""The homepage's example chain must hold under Etch's own formula, before any script runs."""
import hashlib
import re
from html import unescape
from pathlib import Path
from unittest.mock import patch

from etch.chain import AuditChain

PAGE = (Path(__file__).parent.parent / "site" / "index.html").read_text(encoding="utf-8")


def test_example_seals_match_the_chain():
    rows = re.findall(r'<div class="rec[^"]*" data-at="([\d.]+)">(.*?)<span class="seal">seal (\w+)</span>', PAGE)
    assert len(rows) == 5
    chain = AuditChain()
    for at, body, seal in rows:
        text = unescape(re.search(r'value="([^"]*)"|<div class="text">(.*?)</div>', body).expand(r"\1\2"))
        with patch("etch.chain.time.time", return_value=float(at)):
            entry = chain.append("content_proof", {"content_hash": hashlib.sha256(text.encode()).hexdigest()})
        assert entry.mmr_root.startswith(seal), text
    for element in ("kept", "now"):
        assert f'<dd id="{element}">{chain.current_root()}</dd>' in PAGE


def test_install_command_names_our_package():
    """`etch` on PyPI belongs to someone else."""
    assert "etch-provenance" in PAGE
    assert not re.search(r"pip install (<em>)?\"?etch(?!-provenance)", PAGE)
