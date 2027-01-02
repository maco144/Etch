"""The privacy notice and the docs around the email hash stay true whatever day it goes live."""
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
SITE_ASSETS = ROOT / "site" / "assent" / "assets"

# Plain emails are stored until the hashing version is deployed, so no text may name a go-live date.
GO_LIVE_DATE = re.compile(r"28 Dec(ember)? 2026|2026-12-28")
DATELESS = [
    "assent-app/src/routes/Privacy.tsx",
    "assent-app/src/components/VerifyChain.tsx",
    "assent-app/src/lib/etch.ts",
    "etch/assent_agent.py",
    "docs/ETCH_ASSENT_SPEC.md",
    "README.md",
]


def _bundle() -> str:
    return "".join(p.read_text(encoding="utf-8") for p in SITE_ASSETS.glob("*.js"))


def test_no_go_live_date_for_email_hashing():
    hits = [f for f in DATELESS if GO_LIVE_DATE.search((ROOT / f).read_text(encoding="utf-8"))]
    assert not hits
    assert not GO_LIVE_DATE.search(_bundle())


def test_privacy_and_send_pages_mention_backups_after_30_days():
    privacy = (ROOT / "assent-app/src/routes/Privacy.tsx").read_text(encoding="utf-8")
    send = (ROOT / "assent-app/src/routes/Send.tsx").read_text(encoding="utf-8")
    assert "kept for 30 days, then deleted. Encrypted backups" in privacy
    assert re.search(r"30 days after upload, and encrypted backups keep a copy for a limited\s+time", send)
    assert "Older signatures" in privacy
    bundle = _bundle()
    assert "Encrypted backups of Etch" in bundle, "site/assent is stale: rebuild it"
    assert "Older signatures" in bundle, "site/assent is stale: rebuild it"


def test_readme_says_set_salt_first_and_keep_a_copy():
    row = next(line for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
               if line.startswith("| `ETCH_ASSENT_EMAIL_SALT`"))
    assert "Set it before" in row and "refused" in row
    assert "safe" in row and "copy" in row and "never change it" in row


def test_docker_compose_passes_the_salt_to_etch():
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    etch_service = text.split("\n  etch:\n", 1)[1].split("\n  postgres:\n", 1)[0]
    env = etch_service.split("environment:\n", 1)[1].split("\n    volumes:", 1)[0]
    assert re.search(r'^\s+ETCH_ASSENT_EMAIL_SALT: "\$\{ETCH_ASSENT_EMAIL_SALT:-\}"$', env, re.MULTILINE)


def test_privacy_names_who_is_responsible_and_a_postal_contact():
    privacy = (ROOT / "assent-app/src/routes/Privacy.tsx").read_text(encoding="utf-8")
    assert "Who is responsible" in privacy
    for part in ("Rising Sun", "95 W Court St", "Doylestown, PA 18901"):
        assert part in privacy
    assert "@" not in privacy.split("Who is responsible", 1)[1], "the contact is postal only"
    assert "95 W Court St" in _bundle(), "site/assent is stale: rebuild it"
