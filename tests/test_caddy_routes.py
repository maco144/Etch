"""deploy/Caddyfile.assent serves every link the Python side builds, and the README states the real limits."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from etch import assent_api, assent_docs_api
from etch.assent_agent import build_sign_link

ROOT = Path(__file__).parent.parent
CADDY = (ROOT / "deploy" / "Caddyfile.assent").read_text()
SPA_ROUTES = set(re.findall(r'<Route path="([^"]+)"', (ROOT / "assent-app" / "src" / "main.tsx").read_text()))
SPA_INDEX = "/assent/index.html"


def _handles(site: str) -> dict[str, str]:
    """``handle <matcher> { body }`` blocks of one site, matcher -> body (one level of braces)."""
    block = CADDY.split(f"\n{site} {{", 1)[1].split("\n}\n", 1)[0]
    return dict(re.findall(r"\n    handle (\S+) \{\n(.*?)\n    \}", block, re.DOTALL))


def _spa_matches(path: str) -> bool:
    parts = path.strip("/").split("/")
    return any(
        len(r.strip("/").split("/")) == len(parts)
        and all(rp.startswith(":") or rp == p for rp, p in zip(r.strip("/").split("/"), parts))
        for r in SPA_ROUTES if r != "*"
    )


def _served_by_spa(site: str, path: str) -> bool:
    """True if Caddy on ``site`` gets ``path`` to an SPA route, directly or after one redirect."""
    for matcher, body in _handles(site).items():
        if not (matcher.endswith("/*") and path.startswith(matcher[:-1])):
            continue
        if redir := re.search(r"redir \* (\S+)", body):
            return _spa_matches(redir.group(1).replace("{uri}", path))
        return f"try_files {{path}} {SPA_INDEX}" in body and _spa_matches(path)
    return False


@pytest.mark.parametrize("page", ["sign", "enroll"])
def test_etch_locker_serves_links_built_by_python(page):
    # ETCH_ASSENT_BASE_URL=https://etch.locker: sign links (assent_agent) and invites (etch-approvers).
    link = build_sign_link("https://etch.locker", "doc123", "a2V5", "wt", page=page)
    assert _served_by_spa("etch.locker", urlsplit(link).path)


def test_unknown_paths_are_not_mistaken_for_spa_routes():
    assert not _served_by_spa("etch.locker", "/nope/doc123")
    assert not _spa_matches("/assent/enroll/doc123")


def test_readme_states_the_assent_rate_limits():
    readme = (ROOT / "README.md").read_text()
    stamp = next(line for line in readme.splitlines() if "`/v1/assent/stamp`" in line)
    assert f"{assent_api.NEW_DOCUMENTS_PER_WINDOW} new documents" in stamp
    assert f"{assent_api.FOLLOW_ON_EVENTS_PER_WINDOW} other events" in stamp
    assert assent_api.RATE_LIMIT_WINDOW_SECONDS == 3600 and "per hour" in stamp
    docs = next(line for line in readme.splitlines() if "`/v1/assent/document" in line)
    assert f"{assent_docs_api.UPLOAD_MAX_REQUESTS} uploads/hr" in docs
    assert f"{assent_docs_api.MAX_DOCUMENT_BYTES // (1024 * 1024)} MB" in docs
