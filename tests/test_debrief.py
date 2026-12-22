"""The public sample debrief (site/debrief): its stamp is permanent, so the files must never drift from it."""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

PAGE = Path(__file__).parents[1] / "site" / "debrief"
DEBRIEF = (PAGE / "debrief.json").read_bytes()
RECEIPT = json.loads((PAGE / "receipt.json").read_text())
HTML = (PAGE / "index.html").read_text()
ROOT = re.search(r"--root ([0-9a-f]{64})", HTML)[1]

_spec = importlib.util.spec_from_file_location("debrief_verify", PAGE / "verify.py")
verify = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify)


def test_the_published_debrief_verifies():
    assert verify.problems(DEBRIEF, RECEIPT, ROOT) == []


def test_an_edit_or_a_wrong_root_is_caught():
    assert verify.problems(DEBRIEF.replace(b"02:33", b"02:16"), RECEIPT, ROOT)
    assert verify.problems(DEBRIEF, RECEIPT, "0" * 64)


def test_the_page_embeds_the_same_files():
    def embedded(name):
        return re.search(rf'<script type="application/json" id="{name}">(.*?)</script>', HTML, re.DOTALL)[1]
    assert embedded("debrief").encode() == DEBRIEF
    assert json.loads(embedded("receipt")) == RECEIPT
