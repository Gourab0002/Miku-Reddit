from types import SimpleNamespace

from reddit_mod.rules import parse_rules


def rule(raw: dict):
    errors: list[str] = []
    rules = parse_rules([raw], errors)
    assert errors == [], errors
    return rules[0]


def submission(**overrides):
    data = dict(
        name="t3_post",
        title="Hello",
        selftext="Body text",
        author=SimpleNamespace(name="alice"),
        subreddit=SimpleNamespace(display_name="mysub"),
        domain="www.Example.com",
        url="https://example.com/a",
        permalink="/r/mysub/comments/post/hello/",
        created_utc=1_700_000_000,
        num_reports=0,
        is_self=False,
        over_18=False,
        link_flair_text="",
        locked=False,
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def comment(**overrides):
    data = dict(
        name="t1_comment",
        body="A comment",
        link_id="t3_post",
        author=SimpleNamespace(name="alice"),
        subreddit=SimpleNamespace(display_name="mysub"),
        permalink="/r/mysub/comments/post/_/comment/",
        created_utc=1_700_000_100,
        num_reports=0,
        locked=False,
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def modmail(**overrides):
    message = overrides.pop(
        "message",
        SimpleNamespace(id="m1", body="please review", author=SimpleNamespace(name="alice")),
    )
    data = dict(
        id="abc",
        subject="Ban appeal",
        is_internal=False,
        participant=SimpleNamespace(name="alice"),
        owner=SimpleNamespace(display_name="mysub"),
        messages=[message],
        last_updated="2026-11-29T12:00:00.000000+0000",
    )
    data.update(overrides)
    return SimpleNamespace(**data)
