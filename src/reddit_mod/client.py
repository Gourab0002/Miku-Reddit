"""Build a PRAW client from environment variables."""

from __future__ import annotations

import os

REQUIRED = (
    "REDDIT_CLIENT_ID",
    "REDDIT_CLIENT_SECRET",
    "REDDIT_USERNAME",
    "REDDIT_PASSWORD",
)


class CredentialsError(Exception):
    pass


def missing_credentials() -> list[str]:
    return [name for name in REQUIRED if not os.environ.get(name, "").strip()]


def build_reddit(user_agent: str):
    missing = missing_credentials()
    if missing:
        raise CredentialsError(
            "Missing environment variables: "
            + ", ".join(missing)
            + ". Copy .env.example to .env and fill them in."
        )
    import praw

    return praw.Reddit(
        client_id=os.environ["REDDIT_CLIENT_ID"].strip(),
        client_secret=os.environ["REDDIT_CLIENT_SECRET"].strip(),
        username=os.environ["REDDIT_USERNAME"].strip(),
        password=os.environ["REDDIT_PASSWORD"],
        user_agent=user_agent,
        check_for_updates=False,
        ratelimit_seconds=60,
        timeout=30,
    )
