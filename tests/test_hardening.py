"""Startup, polling, config, and retry-safety checks."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from helpers import rule, submission

from reddit_mod.actions import ActionExecutor
from reddit_mod.config import ConfigError, parse_config
from reddit_mod.engine import Engine
from reddit_mod.items import AuthorInfo, normalize
from reddit_mod.rules import parse_rules
from reddit_mod.state import State

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
UA = "linux:miku:1.0.0 (by /u/ModBot)"


def _config(tmp_path, names=("alpha",), **overrides):
    raw = {
        "bot": {"user_agent": UA, "dry_run": True},
        "subreddits": list(names),
        "log": {"path": False},
        "state": {"path": "state.sqlite"},
        "streams": {"submissions": False, "comments": False, "modqueue": False, "reports": False,
                    "modmail": False, "edited": False},
        "rules": [],
    }
    for key, value in overrides.items():
        raw[key] = value
    return raw


def _parse(tmp_path, **overrides):
    raw = _config(tmp_path, **overrides)
    if not any(raw["streams"].values()):
        raw["streams"]["modqueue"] = True
    return parse_config(raw, base_dir=tmp_path)


# 1. A failed moderated-communities lookup at startup must not crash the service.
def test_moderated_list_failure_at_startup_does_not_raise(tmp_path):
    from reddit_mod.runner import Runner

    def failing_listing(limit=None):
        raise RuntimeError("503 while listing moderated communities")
        yield  # pragma: no cover

    class Reddit:
        user = SimpleNamespace(moderator_subreddits=failing_listing)

        def subreddit(self, name):
            return SimpleNamespace(display_name=name)

    raw = _config(tmp_path, names=["mod"])
    raw["streams"]["submissions"] = True
    config = parse_config(raw, base_dir=tmp_path)
    runner = Runner(config, reddit=Reddit(), sleep=lambda _s: None)
    try:
        assert runner._open_streams() == []
        assert runner._mod_list_ok is False
    finally:
        runner.close()


# 2. subreddits: [mod] reads modmail through subreddit("all"), not entity=mod.
def test_mod_modmail_uses_all(tmp_path):
    from reddit_mod.runner import Runner

    asked = []

    class Modmail:
        def conversations(self, **kwargs):
            return []

    class Reddit:
        def subreddit(self, name):
            asked.append(name)
            return SimpleNamespace(modmail=Modmail())

    config = _parse(tmp_path, subreddits=["mod"])
    runner = Runner(config, reddit=Reddit(), sleep=lambda _s: None)
    try:
        runner._each_modmail()
    finally:
        runner.close()
    assert asked and set(asked) == {"all"}


def _queue_runner(tmp_path, items, **startup):
    from reddit_mod.runner import Runner

    class Mod:
        def modqueue(self, limit=None):
            return iter(list(items))

    class Reddit:
        def subreddit(self, name):
            return SimpleNamespace(mod=Mod())

    raw = _config(tmp_path)
    raw["streams"]["modqueue"] = True
    raw["startup"] = startup
    runner = Runner(parse_config(raw, base_dir=tmp_path), reddit=Reddit(), sleep=lambda _s: None)
    handled = []
    runner.dispatch = lambda item, source: handled.append(item.name)
    return runner, handled


# 3. Normal polls read the head of the queue; every FULL_SWEEP_EVERY-th poll reads it all.
def test_polls_read_the_head_and_sometimes_the_whole_queue(tmp_path):
    from reddit_mod import runner as runner_mod

    items = [SimpleNamespace(name=f"t3_{i:04d}") for i in range(250)]
    runner, handled = _queue_runner(tmp_path, items)
    try:
        runner._poll_queues()
        assert len(handled) == 100
        handled.clear()
        for _ in range(runner_mod.FULL_SWEEP_EVERY - 1):
            runner._poll_queues()
        assert len(handled) == 100 * (runner_mod.FULL_SWEEP_EVERY - 2) + 250
    finally:
        runner.close()


# 3. Unchanged modmail is not fetched or dispatched again.
def test_unchanged_modmail_is_not_fetched_again(tmp_path):
    from reddit_mod.runner import Runner

    stamp = {"value": datetime.now(UTC).isoformat()}
    fetched = []
    handled = []

    class Modmail:
        def conversations(self, state, **kwargs):
            if state != "all":
                return []
            return [SimpleNamespace(id="c1", last_updated=stamp["value"])]

        def __call__(self, convo_id):
            fetched.append(convo_id)
            return SimpleNamespace(id=convo_id, messages=[SimpleNamespace(id="m")])

    class Reddit:
        def subreddit(self, name):
            return SimpleNamespace(modmail=Modmail())

    raw = _config(tmp_path)
    raw["streams"]["modmail"] = True
    runner = Runner(parse_config(raw, base_dir=tmp_path), reddit=Reddit(), sleep=lambda _s: None)
    runner.dispatch = lambda item, source: handled.append(item.id)
    try:
        runner._each_modmail()
        runner._each_modmail()
        assert fetched == ["c1"] and handled == ["c1"]
        stamp["value"] = (datetime.now(UTC) + timedelta(seconds=5)).isoformat()
        runner._each_modmail()
        assert fetched == ["c1", "c1"] and handled == ["c1", "c1"]
    finally:
        runner.close()


def test_has_messages_does_not_trigger_a_lazy_fetch():
    from reddit_mod.runner import _has_messages

    class ModmailConversation:
        """Stands in for PRAW's lazy object, whose __getattr__ fetches from Reddit."""

        def __getattr__(self, name):
            raise AssertionError(f"fetched {name}")

    assert _has_messages(ModmailConversation()) is False


# 4. startup.limit is honoured, and drain off leaves waiting items alone on later polls.
def test_drain_off_skips_items_waiting_at_startup(tmp_path):
    items = [SimpleNamespace(name="t3_0001"), SimpleNamespace(name="t3_0002")]
    runner, handled = _queue_runner(tmp_path, items, drain_modqueue=False)
    try:
        runner._drain()
        assert handled == []
        items.insert(0, SimpleNamespace(name="t3_0003"))
        runner._poll_queues()
        assert handled == ["t3_0003"]
    finally:
        runner.close()


def test_startup_limit_caps_the_startup_read(tmp_path):
    items = [SimpleNamespace(name=f"t3_{i:04d}") for i in range(10)]
    runner, handled = _queue_runner(tmp_path, items, limit=3)
    try:
        runner._drain()
        assert len(handled) == 3
    finally:
        runner.close()


# 5. Quoted booleans are rejected at load.
@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw["bot"].__setitem__("dry_run", "false"),
        lambda raw: raw["streams"].__setitem__("modqueue", "yes"),
        lambda raw: raw.__setitem__("startup", {"drain_modqueue": "false"}),
        lambda raw: raw["rules"][0].__setitem__("enabled", "false"),
        lambda raw: raw["rules"][0].__setitem__("stop_after_match", 0),
        lambda raw: raw["rules"][0]["when"].__setitem__("is_self", "true"),
        lambda raw: raw["rules"][0]["actions"].__setitem__(0, {"remove": {"spam": "false"}}),
        lambda raw: raw["rules"][0]["actions"].__setitem__(0, {"reply": {"text": "x", "distinguish": "yes"}}),
    ],
)
def test_quoted_booleans_are_rejected(tmp_path, mutate):
    raw = _config(tmp_path)
    raw["streams"]["modqueue"] = True
    raw["rules"] = [{"name": "r", "on": ["submission"], "when": {"domain_in": ["x.com"]}, "actions": ["remove"]}]
    mutate(raw)
    with pytest.raises(ConfigError, match="true or false"):
        parse_config(raw, base_dir=tmp_path)


# 6. Reply templates are checked at load.
@pytest.mark.parametrize("text", ["Hi {author.name}", "Hi {0}", "Hi {}", "Hi {author!r}", "Hi {author:>9}", "Hi {nope}", "Hi {"])
def test_bad_templates_are_rejected(text):
    errors: list[str] = []
    parse_rules([{"name": "t", "on": ["submission"], "match_all": True, "actions": [{"reply": {"text": text}}]}], errors)
    assert errors and "placeholder" in errors[0]


def test_good_templates_and_literal_braces_are_accepted():
    errors: list[str] = []
    parse_rules(
        [
            {
                "name": "t",
                "on": ["submission"],
                "match_all": True,
                "actions": [
                    {"reply": {"text": "Hi u/{author} in r/{subreddit}: {{see rules}} {permalink}"}},
                    {"ban": {"confirm": True, "permanent": True, "message": "Banned from r/{subreddit}"}},
                ],
            }
        ],
        errors,
    )
    assert errors == []


# 7. The author cache stays bounded.
def test_author_cache_is_bounded(tmp_path, monkeypatch):
    from reddit_mod import engine as engine_mod

    monkeypatch.setattr(engine_mod, "AUTHOR_CACHE_LIMIT", 3)
    state = State(tmp_path / "s.sqlite")
    engine = Engine(
        rules=[], executor=ActionExecutor(None, dry_run=True), state=state,
        authors=lambda name: AuthorInfo(name, 0.0, 1, 1), dry_run=True, max_actions_per_hour=0,
        now=lambda: NOW,
    )
    try:
        for i in range(10):
            engine._author(normalize(submission(author=SimpleNamespace(name=f"user{i}")), "submission"))
        assert list(engine._author_cache) == ["user7", "user8", "user9"]
    finally:
        state.close()


# 8. A ban on a deleted account is skipped, not failed.
def test_ban_without_author_is_a_skip():
    item = normalize(submission(author=None), "submission")
    result = ActionExecutor(None, dry_run=False).execute(
        "ban", {"confirm": True, "permanent": True}, item
    )
    assert result.ok and result.skipped


# 9. Only one process can hold the state lock.
def test_second_instance_lock_is_refused(tmp_path):
    from reddit_mod.lock import AlreadyRunning, InstanceLock

    first = InstanceLock(tmp_path / "state.sqlite.lock")
    first.acquire()
    second = InstanceLock(tmp_path / "state.sqlite.lock")
    try:
        with pytest.raises(AlreadyRunning):
            second.acquire()
    finally:
        first.release()
    second.acquire()
    second.release()


# 10. on: [edited] can carry content actions; author-deleted posts are not "removed".
def test_edited_target_accepts_content_actions():
    errors: list[str] = []
    parse_rules([{"name": "e", "on": ["edited"], "match_all": True, "actions": ["remove", {"flair": {"text": "x"}}]}], errors)
    assert errors == []


def test_author_deleted_post_is_not_removed():
    assert normalize(submission(removed_by_category="deleted"), "submission").removed is False
    assert normalize(submission(removed_by_category="moderator"), "submission").removed is True


# 11. A reply retried after a transient failure is not posted twice.
def test_retried_reply_is_not_posted_twice(tmp_path):
    posted = []
    attempts = {"n": 0}

    class Post(SimpleNamespace):
        def reply(self, text):
            attempts["n"] += 1
            if attempts["n"] == 1:
                # Reddit accepted the reply, but the response timed out.
                posted.append(text)
                exc = RuntimeError("timeout")
                exc.response = SimpleNamespace(status_code=504)
                raise exc
            posted.append(text)
            return SimpleNamespace(mod=SimpleNamespace(distinguish=lambda **k: None, lock=lambda: None))

    class Reddit:
        def redditor(self, name):
            assert name == "ModBot"
            own = [SimpleNamespace(parent_id="t3_post")] if posted else []
            return SimpleNamespace(comments=SimpleNamespace(new=lambda limit: iter(own)))

    reply_rule = rule({"name": "r", "on": ["submission"], "match_all": True, "actions": [{"reply": {"text": "hello"}}]})
    state = State(tmp_path / "s.sqlite")
    engine = Engine(
        rules=[reply_rule], executor=ActionExecutor(Reddit(), dry_run=False, me="ModBot"), state=state,
        authors=lambda name: None, dry_run=False, max_actions_per_hour=0, now=lambda: NOW,
    )
    item = normalize(Post(**submission().__dict__), "submission")
    try:
        engine.handle(item)
        assert engine.needs_retry
        engine.handle(item)
        engine.handle(item)
    finally:
        state.close()
    assert posted == ["hello"]


# 12. Old failures are pruned; successes stay so actions are not repeated.
def test_prune_keeps_successes(tmp_path):
    state = State(tmp_path / "s.sqlite")
    try:
        for ok in (True, False):
            state.record(dedupe_id="t3_a", rule_name="r", action_index=0, action="remove", detail="",
                         dry_run=False, ok=ok, transient=False, error=None, created_at="2020-01-01T00:00:00Z")
        state.record(dedupe_id="t3_b", rule_name="r", action_index=0, action="remove", detail="",
                     dry_run=False, ok=False, transient=False, error=None)
        assert state.prune_failures("2025-01-01T00:00:00Z") == 1
        assert [row["ok"] for row in state.recent(10)] == [0, 1]
    finally:
        state.close()

