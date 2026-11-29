from types import SimpleNamespace

from reddit_mod.actions import ActionExecutor, render
from reddit_mod.items import normalize

from helpers import submission


class Boom:
    def __getattr__(self, name):
        raise AssertionError(f"reddit was called: {name}")


def test_dry_run_does_not_call_reddit():
    item = normalize(submission(), "submission")
    item.raw = Boom()
    result = ActionExecutor(None, dry_run=True).execute("remove", {"mod_note": "blocked domain"}, item)
    assert result.ok
    assert "blocked domain" in result.detail


def test_live_remove_approve_and_reply():
    calls = []

    class NewMod:
        def distinguish(self, **kwargs):
            calls.append(("distinguish", kwargs))

        def lock(self):
            calls.append(("lock", {}))

    class Raw:
        def __init__(self):
            self.mod = self

        def remove(self, **kwargs):
            calls.append(("remove", kwargs))

        def approve(self):
            calls.append(("approve", {}))

        def reply(self, text):
            calls.append(("reply", text))
            return SimpleNamespace(mod=NewMod())

    item = normalize(submission(title="Question?"), "submission")
    item.raw = Raw()
    executor = ActionExecutor(None, dry_run=False)
    assert executor.execute("remove", {"mod_note": "note", "spam": False}, item).ok
    assert executor.execute("approve", {}, item).ok
    assert executor.execute(
        "reply",
        {"text": "Hi u/{author} in r/{subreddit}", "distinguish": True, "lock": True},
        item,
    ).ok
    assert ("remove", {"spam": False, "mod_note": "note"}) in calls
    assert ("approve", {}) in calls
    assert ("reply", "Hi u/alice in r/mysub") in calls
    assert ("distinguish", {"how": "yes", "sticky": False}) in calls
    assert ("lock", {}) in calls


def test_live_ban_uses_the_subreddit():
    banned = []

    class Banned:
        def add(self, name, **kwargs):
            banned.append((name, kwargs))

    class Reddit:
        def subreddit(self, name):
            assert name == "mysub"
            return SimpleNamespace(banned=Banned())

    item = normalize(submission(), "submission")
    result = ActionExecutor(Reddit(), dry_run=False).execute(
        "ban",
        {
            "confirm": True,
            "permanent": False,
            "duration_days": 7,
            "message": "Banned from r/{subreddit}",
            "note": "spam",
            "reason": "spam",
        },
        item,
    )
    assert result.ok
    name, kwargs = banned[0]
    assert name == "alice"
    assert kwargs["duration"] == 7
    assert kwargs["ban_message"] == "Banned from r/mysub"


def test_live_modmail_reply_is_keyword_only():
    from helpers import modmail

    seen = {}

    class Raw:
        def reply(self, *, body, author_hidden=False, internal=False):
            seen["body"] = body
            seen["hidden"] = author_hidden
            seen["internal"] = internal

    item = normalize(modmail(), "modmail")
    item.raw = Raw()
    result = ActionExecutor(None, dry_run=False).execute(
        "modmail_reply",
        {"body": "Thanks u/{author}"},
        item,
    )
    assert result.ok
    assert seen == {"body": "Thanks u/alice", "hidden": False, "internal": False}


def test_distinguish_failure_does_not_retry_the_reply():
    replies = {"n": 0}

    class Raw:
        def reply(self, text):
            replies["n"] += 1
            return self

        class mod:
            @staticmethod
            def distinguish(**kwargs):
                raise RuntimeError("distinguish unavailable")

            @staticmethod
            def lock():
                raise RuntimeError("lock unavailable")

    item = normalize(submission(), "submission")
    item.raw = Raw()
    result = ActionExecutor(None, dry_run=False).execute(
        "reply",
        {"text": "Removed", "distinguish": True, "lock": True},
        item,
    )
    assert result.ok
    assert "distinguish failed" in result.detail
    assert replies["n"] == 1


def test_permanent_ban_omits_duration():
    banned = []

    class Banned:
        def add(self, name, **kwargs):
            banned.append(kwargs)

    class Reddit:
        def subreddit(self, name):
            return SimpleNamespace(banned=Banned())

    item = normalize(submission(), "submission")
    result = ActionExecutor(Reddit(), dry_run=False).execute(
        "ban",
        {"confirm": True, "permanent": True, "reason": "spam", "note": "spam"},
        item,
    )
    assert result.ok
    assert "duration" not in banned[0]


def test_flair_on_a_comment_is_skipped():
    from helpers import comment

    item = normalize(comment(), "comment")
    item.raw = Boom()
    result = ActionExecutor(None, dry_run=False).execute("flair", {"text": "Question"}, item)
    assert result.ok and result.skipped


def test_render_leaves_unknown_placeholders():
    item = normalize(submission(), "submission")
    assert render("{author} {missing}", item) == "alice {missing}"


def test_server_error_is_transient():
    item = normalize(submission(), "submission")

    class Raw:
        class mod:
            @staticmethod
            def remove(**kwargs):
                error = RuntimeError("down")
                error.response = SimpleNamespace(status_code=503)
                raise error

    item.raw = Raw()
    result = ActionExecutor(None, dry_run=False).execute("remove", {}, item)
    assert not result.ok
    assert result.transient
