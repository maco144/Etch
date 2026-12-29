import pytest


@pytest.fixture(autouse=True)
def assent_email_salt(monkeypatch: pytest.MonkeyPatch) -> str:
    """Production keeps the salt in the server's environment; tests use a throwaway one."""
    monkeypatch.setenv("ETCH_ASSENT_EMAIL_SALT", "test-salt-not-a-secret")
    return "test-salt-not-a-secret"
