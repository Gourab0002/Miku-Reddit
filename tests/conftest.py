import pytest


@pytest.fixture(autouse=True)
def _clear_user_agent(monkeypatch):
    monkeypatch.delenv("REDDIT_USER_AGENT", raising=False)
