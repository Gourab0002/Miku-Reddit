import sqlite3
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from reddit_mod.actions import ActionExecutor
from reddit_mod.engine import Engine
from reddit_mod.items import AuthorInfo, normalize
from reddit_mod.state import State

from helpers import comment, modmail, rule, submission

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def build(tmp_path, rules, *, dry_run=True, cap=120, authors=None, modmail_age=48):
    state = State(tmp_path / "state.sqlite")
    engine = Engine(
        rules=rules,
        executor=ActionExecutor(reddit=None, dry_run=dry_run),
        state=state,
        authors=authors or (lambda name: None),
        dry_run=dry_run,
        max_actions_per_hour=cap,
        modmail_max_age_hours=modmail_age,
        now=lambda: NOW,
    )
    return engine, state


def test_rule_runs_once_and_stops_later_rules(tmp_path):
    first = rule(
        {"name": "first", "on": ["submission"], "when": {"domain_in": ["example.com"]}, "actions": ["remove"]}
    )
    second = rule(
        {"name": "second", "on": ["submission"], "when": {"domain_in": ["example.com"]}, "actions": ["lock"]}
    )
    engine, state = build(tmp_path, [first, second])
    item = normalize(submission(), "submission")
    try:
        assert engine.handle(item) == 1
        assert engine.handle(item) == 0
        rows = state.recent(10)
    finally:
        state.close()
    assert [row["rule_name"] for row in rows] == ["first"]
    assert engine.acted == 1


def test_live_permanent_failure_is_not_retried(tmp_path):
    calls = {"n": 0}

    class Raw:
        class mod:
            @staticmethod
            def remove(**kwargs):
                calls["n"] += 1
                raise RuntimeError("forbidden")

    item = normalize(submission(), "submission")
    item.raw = Raw()
    remove = rule(
        {"name": "remove", "on": ["submission"], "match_all": True, "actions": ["remove"]}
    )
    engine, state = build(tmp_path, [remove], dry_run=False)
    try:
        engine.handle(item)
        engine.handle(item)
    finally:
        state.close()
    assert calls["n"] == 1
    assert engine.errors == 1


def test_transient_failure_is_retried(tmp_path):
    calls = {"n": 0}

    class Raw:
        class mod:
            @staticmethod
            def remove(**kwargs):
                calls["n"] += 1
                error = RuntimeError("down")
                error.response = SimpleNamespace(status_code=503)
                raise error

    item = normalize(submission(), "submission")
    item.raw = Raw()
    remove = rule(
        {"name": "remove", "on": ["submission"], "match_all": True, "actions": ["remove"]}
    )
    engine, state = build(tmp_path, [remove], dry_run=False)
    try:
        engine.handle(item)
        engine.handle(item)
    finally:
        state.close()
    assert calls["n"] == 2


def test_hourly_cap_blocks_the_next_live_action(tmp_path):
    calls = {"n": 0}

    class Raw:
        def __init__(self):
            self.mod = self

        def remove(self, **kwargs):
            calls["n"] += 1

    remove = rule(
        {"name": "remove", "on": ["submission"], "match_all": True, "actions": ["remove"]}
    )
    engine, state = build(tmp_path, [remove], dry_run=False, cap=1)
    first = normalize(submission(name="t3_one"), "submission")
    second = normalize(submission(name="t3_two"), "submission")
    first.raw = Raw()
    second.raw = Raw()
    try:
        engine.handle(first)
        engine.handle(second)
    finally:
        state.close()
    assert calls["n"] == 1


def test_author_loader_is_used_for_age_rules(tmp_path):
    loaded = []

    def authors(name):
        loaded.append(name)
        return AuthorInfo(name, NOW.timestamp() - 3600, 0, 0)

    age = rule(
        {
            "name": "new",
            "on": ["comment"],
            "when": {"account_age_less_than_days": 2},
            "actions": ["remove"],
        }
    )
    engine, state = build(tmp_path, [age], authors=authors)
    try:
        assert engine.handle(normalize(comment(), "comment")) == 1
        assert engine.handle(normalize(comment(), "comment")) == 0
    finally:
        state.close()
    assert loaded == ["alice"]


def test_old_modmail_is_ignored(tmp_path):
    appeal = rule(
        {
            "name": "appeal",
            "on": ["modmail"],
            "when": {"modmail_from_participant": True},
            "actions": [{"modmail_reply": {"body": "got it"}}],
        }
    )
    engine, state = build(tmp_path, [appeal], modmail_age=48)
    item = normalize(modmail(last_updated="2026-11-20T12:00:00+00:00"), "modmail")
    try:
        assert engine.handle(item) == 0
        assert state.recent(10) == []
    finally:
        state.close()


def test_miku_does_not_moderate_her_own_posts(tmp_path):
    remove = rule(
        {"name": "remove", "on": ["submission"], "match_all": True, "actions": ["remove"]}
    )
    engine, state = build(tmp_path, [remove])
    engine.me = "miku"
    item = normalize(submission(author=SimpleNamespace(name="Miku")), "submission")
    try:
        assert engine.handle(item) == 0
        assert state.recent(10) == []
    finally:
        state.close()


def test_author_cache_expires(tmp_path):
    clock = {"now": NOW}
    loaded = []

    def authors(name):
        loaded.append(clock["now"])
        return AuthorInfo(name, NOW.timestamp() - 3600, 0, 0)

    age = rule(
        {
            "name": "new",
            "on": ["comment"],
            "when": {"account_age_less_than_days": 2},
            "actions": ["remove"],
        }
    )
    engine, state = build(tmp_path, [age], authors=authors)
    engine._now = lambda: clock["now"]
    try:
        engine.handle(normalize(comment(), "comment"))
        engine.handle(normalize(comment(), "comment"))
        clock["now"] = NOW + timedelta(hours=2)
        engine.handle(normalize(comment(), "comment"))
    finally:
        state.close()
    assert loaded == [NOW, NOW + timedelta(hours=2)]


def test_old_database_gains_the_skipped_column(tmp_path):
    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(path)
    db.execute(
        """
        CREATE TABLE actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dedupe_id TEXT NOT NULL,
            rule_name TEXT NOT NULL,
            action_index INTEGER NOT NULL,
            action TEXT NOT NULL,
            detail TEXT NOT NULL,
            dry_run INTEGER NOT NULL,
            ok INTEGER NOT NULL,
            transient INTEGER NOT NULL,
            error TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    db.commit()
    db.close()
    state = State(path)
    try:
        state.record(
            dedupe_id="t3_x",
            rule_name="rule",
            action_index=0,
            action="remove",
            detail="ok",
            dry_run=False,
            ok=True,
            transient=False,
            error=None,
            skipped=False,
        )
        assert state.action_done("t3_x", "rule", 0, dry_run=False)
    finally:
        state.close()


def test_each_community_gets_its_own_stream(tmp_path):
    from reddit_mod.runner import Runner

    log = []

    class Feed:
        def __init__(self, name):
            self.name = name

        def submissions(self, **kwargs):
            log.append((self.name, "submissions", kwargs["skip_existing"]))
            return _idle_stream()

        def comments(self, **kwargs):
            log.append((self.name, "comments", kwargs["skip_existing"]))
            return _idle_stream()

    class Subreddit:
        def __init__(self, name):
            self.stream = Feed(name)

    class Reddit:
        def __init__(self):
            self.subs = {}

        def subreddit(self, name):
            return self.subs.setdefault(name, Subreddit(name))

    config = _watch_config(tmp_path, ["alpha", "beta"])
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
    try:
        streams = runner._open_streams()
        runner._pump(streams)
        runner._pump(streams)
    finally:
        runner.close()
    assert log == [
        ("alpha", "submissions", True),
        ("alpha", "comments", True),
        ("beta", "submissions", True),
        ("beta", "comments", True),
    ]


def test_a_failed_stream_is_reopened_without_skipping_the_backlog(tmp_path):
    from reddit_mod.runner import Runner

    calls = []

    class Feed:
        def submissions(self, **kwargs):
            calls.append(kwargs["skip_existing"])
            if len(calls) == 1:
                def broken():
                    raise RuntimeError("down")
                    yield None

                return broken()
            return _idle_stream()

        def comments(self, **kwargs):
            return _idle_stream()

    class Subreddit:
        stream = Feed()

    class Reddit:
        def subreddit(self, name):
            return Subreddit()

    config = _watch_config(tmp_path, ["alpha"])
    config.streams.comments = False
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
    try:
        streams = runner._open_streams()
        runner._pump(streams)
        streams[0].disabled_until = 0
        runner._pump(streams)
    finally:
        runner.close()
    assert calls == [True, False]


def _idle_stream():
    while True:
        yield None


def _watch_config(tmp_path, names):
    from reddit_mod.config import parse_config

    return parse_config(
        {
            "bot": {
                "user_agent": "linux:miku:1.0.0 (by /u/ModBot)",
                "dry_run": True,
            },
            "subreddits": names,
            "log": {"path": False},
            "state": {"path": "state.sqlite"},
            "streams": {
                "submissions": True,
                "comments": True,
                "modqueue": False,
                "reports": False,
                "modmail": False,
            },
            "rules": [],
        },
        base_dir=tmp_path,
    )


def test_permanent_failure_retries_after_the_cooldown(tmp_path):
    calls = {"n": 0}
    clock = {"now": NOW}

    class Raw:
        class mod:
            @staticmethod
            def remove(**kwargs):
                calls["n"] += 1
                raise RuntimeError("forbidden")

    remove = rule({"name": "remove", "on": ["submission"], "match_all": True, "actions": ["remove"]})
    engine, state = build(tmp_path, [remove], dry_run=False)
    engine._now = lambda: clock["now"]
    item = normalize(submission(), "submission")
    item.raw = Raw()
    try:
        engine.handle(item)
        engine.handle(item)
        clock["now"] = NOW + timedelta(minutes=16)
        engine.handle(item)
    finally:
        state.close()
    assert calls["n"] == 2


def test_changed_action_retries_immediately(tmp_path):
    calls = {"n": 0}

    class Raw:
        class mod:
            @staticmethod
            def remove(**kwargs):
                calls["n"] += 1
                raise RuntimeError("forbidden")

    remove = rule({"name": "remove", "on": ["submission"], "match_all": True, "actions": ["remove"]})
    engine, state = build(tmp_path, [remove], dry_run=False)
    item = normalize(submission(), "submission")
    item.raw = Raw()
    try:
        engine.handle(item)
        engine.rules[0].actions[0].spec = {"mod_note": "fixed reason"}
        engine.handle(item)
    finally:
        state.close()
    assert calls["n"] == 2


def test_stream_resumes_after_the_saved_item(tmp_path):
    from reddit_mod.runner import Runner

    opened = []

    class Feed:
        def submissions(self, **kwargs):
            opened.append(kwargs)
            return _idle_stream()

    class Subreddit:
        def __init__(self):
            self.stream = Feed()

        def new(self, limit=1):
            return [SimpleNamespace(name="t3_head")]

    class Reddit:
        def subreddit(self, name):
            return Subreddit()

    config = _watch_config(tmp_path, ["alpha"])
    config.streams.comments = False
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
    try:
        runner._pump(runner._open_streams())
        assert opened[0]["skip_existing"] is False
        assert opened[0]["continue_after_id"] == "t3_head"
        runner.dispatch(
            submission(name="t3_zzzz", subreddit=SimpleNamespace(display_name="alpha")),
            "submission",
        )
        opened.clear()
        again = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
        try:
            again._pump(again._open_streams())
        finally:
            again.close()
    finally:
        runner.close()
    assert opened[0]["continue_after_id"] == "t3_zzzz"
    assert opened[0]["skip_existing"] is False


def test_mod_watches_new_posts_in_each_moderated_community(tmp_path):
    from reddit_mod.runner import Runner

    seen = []

    class Feed:
        def __init__(self, name):
            self.name = name

        def submissions(self, **kwargs):
            seen.append(self.name)
            return _idle_stream()

    class Subreddit:
        def __init__(self, name):
            self.stream = Feed(name)

    class Reddit:
        def __init__(self):
            self.subs = {}

        def subreddit(self, name):
            return self.subs.setdefault(name, Subreddit(name))

        class user:
            @staticmethod
            def moderator_subreddits(limit=None):
                return [
                    SimpleNamespace(display_name="Alpha"),
                    SimpleNamespace(display_name="beta"),
                ]

    config = _watch_config(tmp_path, ["mod"])
    config.streams.comments = False
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
    try:
        runner._pump(runner._open_streams())
    finally:
        runner.close()
    assert seen == ["Alpha", "beta"]


def test_one_bad_modmail_does_not_block_the_next(tmp_path):
    from reddit_mod.runner import Runner

    handled = []

    class Conversation:
        def __init__(self, id_, bad=False):
            self.id = id_
            self.messages = [] if bad else [SimpleNamespace(id="m")]
            self.bad = bad

    class Modmail:
        def conversations(self, **kwargs):
            if kwargs.get("state") != "all":
                return []
            return [Conversation("bad", True), Conversation("good")]

        def __call__(self, convo_id):
            if convo_id == "bad":
                raise RuntimeError("missing")
            return Conversation("good")

    class Subreddit:
        modmail = Modmail()

    class Reddit:
        def subreddit(self, name):
            return Subreddit()

    config = _watch_config(tmp_path, ["alpha"])
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
    runner.dispatch = lambda raw, source: handled.append(raw.id)
    try:
        runner._each_modmail()
    finally:
        runner.close()
    assert handled == ["good"]


def test_queue_keeps_going_after_one_bad_item(tmp_path, monkeypatch):
    from reddit_mod import runner as runner_mod
    from reddit_mod.runner import Runner

    monkeypatch.setattr(runner_mod, "MAX_QUEUE_ITEMS", 10)
    limits = []
    handled = []

    class Mod:
        def modqueue(self, limit=None):
            limits.append(limit)
            return [SimpleNamespace(id="one"), SimpleNamespace(id="bad"), SimpleNamespace(id="three")]

        def reports(self, limit=None):
            return []

        def edited(self, limit=None):
            return [SimpleNamespace(id="edited-item")]

    class Subreddit:
        mod = Mod()

    class Reddit:
        def subreddit(self, name):
            return Subreddit()

    config = _watch_config(tmp_path, ["alpha"])
    config.startup_limit = 1
    config.streams.modqueue = True
    config.streams.reports = False
    config.streams.modmail = False
    config.streams.edited = True
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)

    def dispatch(raw, source):
        if raw.id == "bad":
            raise RuntimeError("bad item")
        handled.append((source, raw.id))

    runner.dispatch = dispatch
    try:
        runner._poll_queues()
    finally:
        runner.close()
    assert limits == [None]
    assert handled == [("modqueue", "one"), ("modqueue", "three"), ("edited", "edited-item")]


def test_runner_dispatch_acts_once(tmp_path):
    from reddit_mod.config import parse_config
    from reddit_mod.runner import Runner

    config = parse_config(
        {
            "bot": {
                "user_agent": "linux:miku:1.0.0 (by /u/ModBot)",
                "dry_run": True,
                "idle_sleep_seconds": 2,
                "queue_poll_seconds": 30,
            },
            "subreddits": ["mysub"],
            "log": {"path": False},
            "state": {"path": "state.sqlite"},
            "rules": [
                {
                    "name": "domain",
                    "on": ["submission"],
                    "when": {"domain_in": ["example.com"]},
                    "actions": [{"remove": {"mod_note": "blocked domain"}}],
                }
            ],
        },
        base_dir=tmp_path,
    )
    runner = Runner(config, reddit=SimpleNamespace(), sleep=lambda _seconds: None)
    try:
        runner.dispatch(submission(), "submission")
        runner.dispatch(submission(), "submission")
        assert runner.engine.acted == 1
    finally:
        runner.close()


def test_a_failed_stream_action_does_not_move_the_cursor(tmp_path):
    from reddit_mod.runner import Runner

    class Mod:
        def remove(self, **kwargs):
            raise RuntimeError("forbidden")

    config = _watch_config(tmp_path, ["alpha"])
    config.dry_run = False
    config.rules = [
        rule({"name": "remove", "on": ["submission"], "match_all": True, "actions": ["remove"]})
    ]
    runner = Runner(config, reddit=SimpleNamespace(), sleep=lambda _seconds: None)
    post = submission(name="t3_bbbb", subreddit=SimpleNamespace(display_name="alpha"))
    post.mod = Mod()
    try:
        runner.dispatch(post, "submission")
        assert runner.state.get_cursor("alpha:submission") is None
        assert runner.engine.needs_retry is True
        retry = runner.state.due_retries("9999-01-01T00:00:00Z")
        assert [row["fullname"] for row in retry] == ["t3_bbbb"]
    finally:
        runner.close()


def test_due_retry_runs_and_then_moves_the_cursor(tmp_path):
    from reddit_mod.runner import Runner

    loaded = {}

    class Mod:
        def remove(self, **kwargs):
            loaded["removed"] = True

    class Reddit:
        def info(self, fullnames):
            fullname = fullnames[0]
            post = submission(name=fullname, subreddit=SimpleNamespace(display_name="alpha"))
            post.mod = Mod()
            return [post]

    config = _watch_config(tmp_path, ["alpha"])
    config.dry_run = False
    config.rules = [
        rule({"name": "remove", "on": ["submission"], "match_all": True, "actions": ["remove"]})
    ]
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
    try:
        runner.state.schedule_retry("t3_cccc", "submission", "alpha:submission", "2000-01-01T00:00:00Z")
        runner._run_due_retries()
        assert loaded["removed"] is True
        assert runner.state.due_retries("9999-01-01T00:00:00Z") == []
        assert runner.state.get_cursor("alpha:submission") == "t3_cccc"
    finally:
        runner.close()


def test_modmail_reads_past_the_first_page_and_stops_when_mail_is_old(tmp_path):
    from reddit_mod.runner import Runner

    handled = []
    now = time.time()

    def convo(id_, age):
        return SimpleNamespace(id=id_, messages=[SimpleNamespace(id="m")], last_updated=now - age)

    class Modmail:
        def conversations(self, **kwargs):
            assert kwargs["limit"] is None
            if kwargs.get("state") != "all":
                return []
            return [
                convo("new", 60),
                convo("hour", 3600),
                convo("old", 10 * 86400),
                convo("older", 11 * 86400),
            ]

        def __call__(self, convo_id):
            raise AssertionError(convo_id)

    class Subreddit:
        modmail = Modmail()

    class Reddit:
        def subreddit(self, name):
            return Subreddit()

    config = _watch_config(tmp_path, ["alpha"])
    config.modmail_max_age_hours = 48
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
    runner.dispatch = lambda raw, source: handled.append(raw.id)
    try:
        runner._each_modmail()
    finally:
        runner.close()
    assert handled == ["new", "hour"]


def test_many_streams_are_paced(tmp_path):
    from reddit_mod.runner import Runner

    config = _watch_config(tmp_path, ["alpha"])
    runner = Runner(config, reddit=SimpleNamespace(), sleep=lambda _seconds: None)
    try:
        assert runner._stream_gap(2) == 0
        assert runner._stream_gap(5) == 2
    finally:
        runner.close()


def test_new_community_is_picked_up_while_running(tmp_path):
    from reddit_mod.runner import Runner

    moderated = [SimpleNamespace(display_name="alpha")]

    class Feed:
        def submissions(self, **kwargs):
            return _idle_stream()

    class Subreddit:
        def __init__(self, name):
            self.stream = Feed()
            self.name = name

    class Reddit:
        def __init__(self):
            self.subs = {}

        def subreddit(self, name):
            return self.subs.setdefault(name, Subreddit(name))

        class user:
            @staticmethod
            def moderator_subreddits(limit=None):
                return list(moderated)

    config = _watch_config(tmp_path, ["mod"])
    config.streams.comments = False
    reddit = Reddit()
    runner = Runner(config, reddit=reddit, sleep=lambda _seconds: None)
    try:
        streams = runner._open_streams()
        assert [stream.key for stream in streams] == ["alpha:submission"]
        moderated.append(SimpleNamespace(display_name="beta"))
        runner._sync_streams(streams)
        assert [stream.key for stream in streams] == ["alpha:submission", "beta:submission"]
    finally:
        runner.close()


def test_praw_stream_repeats_history_after_an_empty_fetch(tmp_path):
    """PRAW 8 clears continue_after_id when a fetch is empty. Miku must drop those items."""
    from praw.models.util import stream_generator

    from reddit_mod.runner import Runner, _Stream

    calls = []

    class Thing:
        def __init__(self, fullname):
            self.fullname = fullname
            self.name = fullname
            self.title = "hello"
            self.selftext = ""
            self.is_self = True
            self.author = "alice"
            self.subreddit = SimpleNamespace(display_name="alpha")
            self.created_utc = 10

    def listing(limit=100, params=None):
        before = None if params is None else params.get("before")
        calls.append(before)
        if before == "t3_m":
            return []
        return [Thing("t3_z"), Thing("t3_m"), Thing("t3_c")]

    config = _watch_config(tmp_path, ["alpha"])
    runner = Runner(config, reddit=SimpleNamespace(), sleep=lambda _seconds: None)
    seen = []
    runner.dispatch = lambda raw, source: seen.append(raw.fullname)
    stream = _Stream(
        "submission",
        "r/alpha submissions",
        "alpha:submission",
        lambda: stream_generator(
            listing,
            pause_after=-1,
            skip_existing=False,
            continue_after_id="t3_m",
            attribute_name="fullname",
        ),
    )
    try:
        runner.state.advance_cursor("alpha:submission", "t3_m")
        runner._pump([stream])
        runner._pump([stream])
    finally:
        runner.close()
    assert calls[0] == "t3_m"
    assert None in calls[1:]
    assert seen == ["t3_z"]


def test_failed_remove_does_not_send_the_reply(tmp_path):
    calls = []

    class Raw:
        def __init__(self):
            self.mod = self

        def remove(self, **kwargs):
            calls.append("remove")
            raise RuntimeError("forbidden")

        def reply(self, text):
            calls.append("reply")
            return self

    remove_and_reply = rule(
        {
            "name": "remove",
            "on": ["submission"],
            "match_all": True,
            "actions": [
                "remove",
                {"reply": {"text": "Removed", "distinguish": True}},
            ],
        }
    )
    engine, state = build(tmp_path, [remove_and_reply], dry_run=False)
    item = normalize(submission(), "submission")
    item.raw = Raw()
    try:
        engine.handle(item)
        engine.handle(item)
    finally:
        state.close()
    assert calls == ["remove"]


def test_author_lookup_failure_is_not_treated_as_a_pass(tmp_path):
    loaded = []

    def authors(name):
        loaded.append(name)
        raise RuntimeError("503")

    age = rule(
        {
            "name": "new",
            "on": ["submission"],
            "when": {"account_age_less_than_days": 2},
            "actions": ["remove"],
        }
    )
    engine, state = build(tmp_path, [age], authors=authors)
    item = normalize(submission(), "submission")
    try:
        assert engine.handle(item) == 0
        assert engine.needs_retry is True
        assert engine.handle(item) == 0
        assert loaded == ["alice", "alice"]
        assert state.recent(10) == []
    finally:
        state.close()


def test_other_moderators_are_left_alone(tmp_path):
    remove = rule({"name": "remove", "on": ["submission"], "match_all": True, "actions": ["remove"]})
    engine, state = build(tmp_path, [remove])
    engine.moderators = lambda subreddit: {"moddy"}
    item = normalize(submission(author=SimpleNamespace(name="Moddy")), "submission")
    try:
        assert engine.handle(item) == 0
        assert state.recent(10) == []
    finally:
        state.close()


def test_retries_stop_after_the_attempt_limit(tmp_path):
    from reddit_mod.runner import MAX_RETRY_ATTEMPTS, Runner

    class Reddit:
        def info(self, fullnames):
            raise RuntimeError("still gone")

    config = _watch_config(tmp_path, ["alpha"])
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
    try:
        runner.state.schedule_retry("t3_gone", "submission", "alpha:submission", "2000-01-01T00:00:00Z")
        for _ in range(MAX_RETRY_ATTEMPTS):
            runner._run_due_retries()
            row = runner.state._db.execute(
                "UPDATE retries SET not_before = ? WHERE fullname = ?",
                ("2000-01-01T00:00:00Z", "t3_gone"),
            )
            runner.state._db.commit()
            del row
        assert runner.state.due_retries("9999-01-01T00:00:00Z") == []
        assert runner.state.get_cursor("alpha:submission") == "t3_gone"
    finally:
        runner.close()


def test_wrong_password_exits_2(tmp_path, monkeypatch):
    from reddit_mod.cli import is_login_error, main

    class Response:
        status_code = 401

    class OAuthException(Exception):
        def __init__(self):
            self.response = Response()
            super().__init__("invalid_grant error processing request")

    assert is_login_error(OAuthException())
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
bot:
  user_agent: "linux:miku:1.0.0 (by /u/ModBot)"
  dry_run: true
subreddits: [alpha]
rules: []
log:
  path: false
state:
  path: state.sqlite
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("REDDIT_CLIENT_ID", "id")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "secret")
    monkeypatch.setenv("REDDIT_USERNAME", "miku")
    monkeypatch.setenv("REDDIT_PASSWORD", "nope")
    monkeypatch.chdir(tmp_path)

    def serve(self):
        raise OAuthException()

    monkeypatch.setattr("reddit_mod.runner.Runner.serve", serve)
    try:
        main(["run", "--config", str(config_path)])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("expected exit 2")


def test_modmail_request_error_does_not_escape(tmp_path):
    from reddit_mod.runner import Runner

    class Modmail:
        def conversations(self, **kwargs):
            def broken():
                raise RuntimeError("403 mail")
                yield None

            return broken()

    class Subreddit:
        modmail = Modmail()

    class Reddit:
        def subreddit(self, name):
            return Subreddit()

    config = _watch_config(tmp_path, ["alpha"])
    config.streams.modmail = True
    config.streams.edited = False
    runner = Runner(config, reddit=Reddit(), sleep=lambda _seconds: None)
    try:
        runner._drain()
        runner._poll_queues()
    finally:
        runner.close()
