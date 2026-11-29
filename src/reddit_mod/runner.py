"""Long-running loop: drain queues, watch new content, poll mod tools."""

from __future__ import annotations

import logging
import signal
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Iterator

from reddit_mod.actions import ActionExecutor
from reddit_mod.client import build_reddit
from reddit_mod.config import Config
from reddit_mod.engine import Engine
from reddit_mod.items import AuthorInfo, _field, _timestamp, normalize
from reddit_mod.state import State, _fullname_rank

log = logging.getLogger("reddit_mod")

MAX_QUEUE_ITEMS = 1000
STREAM_BUDGET_PER_MINUTE = 30
MOD_LIST_REFRESH_SECONDS = 900
MAX_RETRY_ATTEMPTS = 5
# Most polls read only the head of each queue. Every FULL_SWEEP_EVERY polls, one reads
# the whole queue (up to MAX_QUEUE_ITEMS) so older items that changed are still seen.
FULL_SWEEP_EVERY = 20
MOD_LIST_RETRY_SECONDS = 60
MODMAIL_SEEN_LIMIT = 5000
FAILED_ROW_DAYS = 30


class _StreamOpener:
    """Open one community stream, resuming after the newest item already seen."""

    def __init__(self, subreddit: Any, kind: str, state: State, key: str):
        self.subreddit = subreddit
        self.kind = kind
        self.state = state
        self.key = key
        self.anchored = state.get_cursor(key) is not None

    def __call__(self) -> Iterator[Any]:
        method = getattr(self.subreddit.stream, self.kind)
        cursor = self.state.get_cursor(self.key)
        if cursor:
            self.anchored = True
            return method(pause_after=-1, skip_existing=False, continue_after_id=cursor)
        if not self.anchored:
            newest = _newest_fullname(self.subreddit, self.kind)
            self.anchored = True
            if newest:
                self.state.advance_cursor(self.key, newest)
                return method(pause_after=-1, skip_existing=False, continue_after_id=newest)
            # No saved position and the head of the listing could not be read.
            # Skip the current page once so the first start does not act on history.
            return method(pause_after=-1, skip_existing=True)
        # A later reopen has no cursor only when the first anchor failed.
        # Do not skip, or posts from the outage disappear.
        return method(pause_after=-1, skip_existing=False)


def _ensure_stream(stream: "_Stream") -> Iterator[Any]:
    if stream.generator is None:
        stream.generator = stream.open_stream()
    return stream.generator


def _newest_fullname(subreddit: Any, kind: str) -> str | None:
    try:
        listing = subreddit.new(limit=1) if kind == "submissions" else subreddit.comments(limit=1)
        for item in listing:
            fullname = _fullname_of(item)
            if fullname:
                return fullname
    except Exception:
        log.warning("could not read the newest %s item", kind, exc_info=True)
    return None


def _fullname_of(item: Any) -> str:
    data = getattr(item, "__dict__", None)
    if isinstance(data, dict):
        name = data.get("name") or data.get("fullname")
        if isinstance(name, str) and name:
            return name
        id_ = data.get("id")
        if isinstance(id_, str) and id_:
            if id_.startswith(("t1_", "t3_")):
                return id_
            prefix = "t3_" if type(item).__name__ == "Submission" else "t1_"
            return f"{prefix}{id_}"
    fullname = getattr(item, "fullname", None)
    return str(fullname) if isinstance(fullname, str) else ""


def _refetch(reddit: Any, fullname: str) -> Any:
    found = list(reddit.info(fullnames=[fullname]))
    if not found:
        raise LookupError(f"{fullname} is gone")
    return found[0]


def _has_messages(raw: Any) -> bool:
    # _field reads only loaded data. getattr on a PRAW object would fetch the conversation.
    return bool(_field(raw, "messages"))

MAX_CONSECUTIVE_FAILURES = 20


@dataclass
class _Stream:
    source: str
    label: str
    key: str
    open_stream: Any
    generator: Iterator[Any] | None = None
    failures: int = 0
    disabled_until: float = 0


class Runner:
    def __init__(self, config: Config, reddit=None, sleep=time.sleep):
        self.config = config
        self.reddit = reddit if reddit is not None else build_reddit(config.user_agent)
        self.sleep = sleep
        self.stopped = False
        self.state = State(config.state_path)
        self._mod_cache: dict[str, tuple[float, set[str] | None]] = {}
        self._mod_list_ok = True
        self._polls = 0
        # Queue items that were already waiting at startup when that queue's drain is off.
        self._startup_skip: dict[str, set[str]] = {}
        # Modmail conversation id -> last_updated already handled.
        self._modmail_seen: dict[str, str] = {}
        self.engine = Engine(
            rules=config.rules,
            executor=ActionExecutor(self.reddit, dry_run=config.dry_run),
            state=self.state,
            authors=self._load_author,
            dry_run=config.dry_run,
            max_actions_per_hour=config.max_actions_per_hour,
            modmail_max_age_hours=config.modmail_max_age_hours,
        )
        self.engine.moderators = self._moderator_names

    def serve(self) -> int:
        self._install_signals()
        me = self.reddit.user.me()
        self.engine.me = str(getattr(me, "name", None) or me).lower()
        self.engine.executor.me = str(getattr(me, "name", None) or me)
        self._prune()
        mode = "dry-run" if self.config.dry_run else "live"
        names = ", ".join(f"r/{name}" for name in self.config.subreddits)
        log.info("%s authenticated as u/%s in %s mode", self.config.name, me, mode)
        log.info("watching %s with %s enabled rule(s)", names, len(self.config.enabled_rules))
        if not self.config.enabled_rules:
            log.warning("no rules are enabled; the bot will watch and take no actions")
        try:
            self._drain()
        except Exception:
            log.exception("startup queue read failed")
        try:
            streams = self._open_streams()
        except Exception:
            # _sync_streams opens them on a later pass.
            log.exception("could not open the post and comment streams")
            streams = []
            self._mod_list_ok = False
        # Startup already read the queues (or marked them as skipped), so the first poll waits.
        next_poll = time.monotonic() + self.config.queue_poll_seconds
        failures = 0
        last_summary = time.monotonic()
        while not self.stopped:
            self._heartbeat()
            try:
                self._pump(streams)
                if time.monotonic() >= next_poll:
                    # Advance the deadline first so a queue error cannot poll again immediately.
                    next_poll = time.monotonic() + self.config.queue_poll_seconds
                    self._poll_queues()
                    self._run_due_retries()
                refresh = MOD_LIST_REFRESH_SECONDS if self._mod_list_ok else MOD_LIST_RETRY_SECONDS
                if time.monotonic() - last_summary >= refresh:
                    self._sync_streams(streams)
                    log.info(
                        "still running; actions=%s errors=%s",
                        self.engine.acted,
                        self.engine.errors,
                    )
                    last_summary = time.monotonic()
                if not self.stopped:
                    # Pace the loop. pause_after=-1 returns immediately, including
                    # when a stream has nothing new.
                    self._interruptible_sleep(self.config.idle_sleep_seconds)
                failures = 0
            except Exception:
                failures += 1
                log.exception("cycle failed (%s/%s)", failures, MAX_CONSECUTIVE_FAILURES)
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    log.error("too many consecutive failures; exiting so the service can restart")
                    return 1
                self._interruptible_sleep(min(300, 2**failures))
        log.info("stopped")
        return 0

    def close(self) -> None:
        self.state.close()

    def dispatch(self, raw: Any, source: str) -> None:
        try:
            item = normalize(raw, source)
        except Exception:
            log.exception("could not read an item from %s", source)
            return
        acted_before = self.engine.acted
        try:
            self.engine.handle(item)
        except Exception:
            log.exception("rule engine failed on %s", getattr(item, "id", source))
        if source in {"submission", "comment"} and item.subreddit and item.id:
            self._note_stream_item(item, source)
        if (
            self.config.delay_seconds
            and not self.config.dry_run
            and self.engine.acted > acted_before
        ):
            self._interruptible_sleep(self.config.delay_seconds)

    def _drain(self) -> None:
        """Read each queue once at startup, up to startup.limit items.

        With drain off, the items already waiting are remembered and left for a person.
        """
        limit = self.config.startup_limit
        if self.config.streams.modqueue:
            self._each_queue("modqueue", "modqueue", limit, act=self.config.drain_modqueue)
        if self.config.streams.reports:
            self._each_queue("reports", "reports", limit, act=self.config.drain_reports)
        if self.config.streams.modmail:
            self._each_modmail(limit, act=self.config.drain_modmail)
        if self.config.streams.edited:
            self._each_queue("edited", "edited", limit)

    def _poll_queues(self) -> int:
        before = self.engine.acted
        self._polls += 1
        full = self._polls % FULL_SWEEP_EVERY == 0
        limit = MAX_QUEUE_ITEMS if full else self.config.queue_poll_limit
        if self.config.streams.modqueue:
            self._each_queue("modqueue", "modqueue", limit)
        if self.config.streams.reports:
            self._each_queue("reports", "reports", limit)
        if self.config.streams.modmail:
            self._each_modmail(limit)
        if self.config.streams.edited:
            self._each_queue("edited", "edited", limit)
        return self.engine.acted - before

    def _each_queue(self, method: str, source: str, ceiling: int = MAX_QUEUE_ITEMS, *, act: bool = True) -> None:
        skip = self._startup_skip.setdefault(source, set())
        for name in self.config.subreddits:
            sub = self.reddit.subreddit(name)
            try:
                listing = getattr(sub.mod, method)(limit=None)
            except Exception:
                log.exception("could not read %s for r/%s", method, name)
                continue
            count = 0
            try:
                for raw in listing:
                    if self.stopped:
                        return
                    count += 1
                    if count > ceiling:
                        log.debug("read the first %s %s items in r/%s", ceiling, source, name)
                        break
                    fullname = _fullname_of(raw)
                    if not act:
                        if fullname:
                            skip.add(fullname)
                        continue
                    if fullname in skip:
                        continue
                    self._one(raw, source, name)
            except Exception:
                log.exception("stopped reading %s for r/%s after %s items", source, name, count)

    def _each_modmail(self, ceiling: int = MAX_QUEUE_ITEMS, *, act: bool = True) -> None:
        cutoff = 0.0
        if self.config.modmail_max_age_hours > 0:
            cutoff = time.time() - self.config.modmail_max_age_hours * 3600
        for name in self.config.subreddits:
            # PRAW sends entity=<name> for a named community. "mod" is not a community;
            # subreddit("all").modmail covers every community this account moderates.
            sub = self.reddit.subreddit("all" if name == "mod" else name)
            # "all" leaves out ban appeals and private mod threads.
            for mail_state in ("all", "appeals", "mod"):
                try:
                    conversations = sub.modmail.conversations(
                        state=mail_state, sort="recent", limit=None
                    )
                except Exception:
                    log.exception("could not read %s modmail for r/%s", mail_state, name)
                    continue
                count = 0
                try:
                    for raw in conversations:
                        if self.stopped:
                            return
                        last_updated = _field(raw, "last_updated") or 0
                        updated = _timestamp(last_updated)
                        if cutoff and updated and updated < cutoff:
                            break
                        count += 1
                        if count > ceiling:
                            log.debug("read the first %s %s modmail conversations in r/%s", ceiling, mail_state, name)
                            break
                        convo_id = str(_field(raw, "id") or "")
                        marker = str(last_updated)
                        if convo_id and self._modmail_seen.get(convo_id) == marker:
                            # Nothing new since it was handled. Skip the full fetch.
                            continue
                        if not act:
                            self._remember_modmail(convo_id, marker)
                            continue
                        try:
                            if not _has_messages(raw) and convo_id:
                                raw = sub.modmail(convo_id)
                            self.dispatch(raw, "modmail")
                            if not self.engine.needs_retry:
                                self._remember_modmail(convo_id, marker)
                        except Exception:
                            log.exception("could not read one modmail conversation in r/%s", name)
                except Exception:
                    log.exception("could not read %s modmail for r/%s", mail_state, name)

    def _remember_modmail(self, convo_id: str, marker: str) -> None:
        if not convo_id:
            return
        self._modmail_seen.pop(convo_id, None)
        self._modmail_seen[convo_id] = marker
        while len(self._modmail_seen) > MODMAIL_SEEN_LIMIT:
            del self._modmail_seen[next(iter(self._modmail_seen))]

    def _prune(self) -> None:
        cutoff = (datetime.now(UTC) - timedelta(days=FAILED_ROW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            removed = self.state.prune_failures(cutoff)
        except Exception:
            log.warning("could not prune old failed rows", exc_info=True)
            return
        if removed:
            log.info("pruned %s failed action rows older than %s days", removed, FAILED_ROW_DAYS)

    def _one(self, raw: Any, source: str, subreddit: str) -> None:
        try:
            self.dispatch(raw, source)
        except Exception:
            log.exception("could not handle one %s item in r/%s", source, subreddit)

    def _content_subreddits(self) -> list[str]:
        """Names to watch for new posts and comments.

        ``mod`` is the combined queue. It is expanded to each community this
        account moderates so new posts are watched too.
        """
        names: list[str] = []
        seen: set[str] = set()
        self._mod_list_ok = True
        for name in self.config.subreddits:
            if name != "mod":
                if name.lower() not in seen:
                    names.append(name)
                    seen.add(name.lower())
                continue
            # The listing is lazy. The request happens while iterating, so both go in the try.
            try:
                moderated = [
                    str(getattr(sub, "display_name", "") or sub)
                    for sub in self.reddit.user.moderator_subreddits(limit=None)
                ]
            except Exception:
                log.exception("could not list communities moderated by this account; trying again soon")
                self._mod_list_ok = False
                continue
            for display in moderated:
                if display and display.lower() not in seen:
                    names.append(display)
                    seen.add(display.lower())
        return names

    def _open_streams(self) -> list[_Stream]:
        streams: list[_Stream] = []
        for name in self._content_subreddits():
            sub = self.reddit.subreddit(name)
            if self.config.streams.submissions:
                streams.append(self._make_stream(sub, name, "submission", "submissions"))
            if self.config.streams.comments:
                streams.append(self._make_stream(sub, name, "comment", "comments"))
        return streams

    def _make_stream(self, subreddit: Any, name: str, source: str, kind: str) -> _Stream:
        key = f"{name.lower()}:{source}"
        return _Stream(
            source,
            f"r/{name} {kind}",
            key,
            _StreamOpener(subreddit, kind, self.state, key),
        )

    def _sync_streams(self, streams: list[_Stream]) -> None:
        """Open streams for communities this account started moderating."""
        existing = {stream.key for stream in streams}
        added: list[str] = []
        for name in self._content_subreddits():
            fresh = False
            for source, kind, enabled in (
                ("submission", "submissions", self.config.streams.submissions),
                ("comment", "comments", self.config.streams.comments),
            ):
                if not enabled:
                    continue
                key = f"{name.lower()}:{source}"
                if key in existing:
                    continue
                streams.append(self._make_stream(self.reddit.subreddit(name), name, source, kind))
                existing.add(key)
                fresh = True
            if fresh:
                added.append(name)
        if added:
            log.info("now watching %s", ", ".join(f"r/{name}" for name in added))

    def _pump(self, streams: list[_Stream]) -> int:
        count = 0
        now = time.monotonic()
        for stream in streams:
            if self.stopped or stream.disabled_until > now:
                continue
            try:
                generator = _ensure_stream(stream)
                ended = True
                for raw in generator:
                    if raw is None or self.stopped:
                        ended = False
                        break
                    if self._at_or_below_cursor(stream, raw):
                        continue
                    self.dispatch(raw, stream.source)
                    count += 1
                if ended:
                    # The generator finished. Open a new one on the next pass.
                    stream.generator = None
                stream.failures = 0
            except Exception:
                stream.failures += 1
                # The generator cannot be resumed. The next open uses the saved
                # cursor, so posts from the outage are still delivered.
                stream.generator = None
                delay = min(300, 2**stream.failures)
                stream.disabled_until = time.monotonic() + delay
                log.exception("%s failed; pausing that stream for %ss", stream.label, delay)
            gap = self._stream_gap(len(streams))
            if gap and not self.stopped:
                self._interruptible_sleep(gap)
        return count

    def _stream_gap(self, stream_count: int) -> float:
        """Spread requests when many communities are watched at once."""
        if stream_count <= 4:
            return 0
        return 60 / STREAM_BUDGET_PER_MINUTE

    def _note_stream_item(self, item, source: str) -> None:
        key = f"{item.subreddit.lower()}:{source}"
        if self.engine.needs_retry:
            not_before = (datetime.now(timezone.utc) + self.engine.retry_delay).strftime("%Y-%m-%dT%H:%M:%SZ")
            attempts = self.state.schedule_retry(item.id, source, key, not_before)
            if attempts >= MAX_RETRY_ATTEMPTS:
                self._give_up(item.id, key)
            return
        self.state.clear_retry(item.id)
        if not self.state.has_earlier_retry(key, item.id):
            self.state.advance_cursor(key, item.id)

    def _give_up(self, fullname: str, stream_key: str) -> None:
        log.error("giving up on %s after %s attempts", fullname, MAX_RETRY_ATTEMPTS)
        self.state.clear_retry(fullname)
        if not self.state.has_earlier_retry(stream_key, fullname):
            self.state.advance_cursor(stream_key, fullname)

    def _run_due_retries(self) -> None:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for row in self.state.due_retries(now):
            if self.stopped:
                return
            try:
                raw = _refetch(self.reddit, row["fullname"])
            except Exception:
                log.exception("could not reload %s for a retry", row["fullname"])
                later = (datetime.now(timezone.utc) + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
                attempts = self.state.schedule_retry(row["fullname"], row["source"], row["stream_key"], later)
                if attempts >= MAX_RETRY_ATTEMPTS:
                    self._give_up(row["fullname"], row["stream_key"])
                continue
            self.dispatch(raw, row["source"])

    def _at_or_below_cursor(self, stream: _Stream, raw: Any) -> bool:
        """Ignore history that PRAW repeats after it drops continue_after_id."""
        cursor = self.state.get_cursor(stream.key)
        if not cursor:
            return False
        fullname = _fullname_of(raw)
        if not fullname:
            return False
        return _fullname_rank(fullname) <= _fullname_rank(cursor)

    def _moderator_names(self, subreddit: str) -> set[str] | None:
        key = subreddit.lower()
        cached = self._mod_cache.get(key)
        now = time.monotonic()
        if cached is not None and now - cached[0] < (60 if cached[1] is None else 3600):
            return cached[1]
        try:
            mods = self.reddit.subreddit(subreddit).moderator()
        except Exception:
            log.warning("could not read moderators of r/%s", subreddit, exc_info=True)
            self._mod_cache[key] = (now, None)
            return None
        names = {str(getattr(mod, "name", mod)).lower() for mod in mods}
        self._mod_cache[key] = (now, names)
        return names

    def _load_author(self, name: str) -> AuthorInfo:
        redditor = self.reddit.redditor(name)
        # Attribute access performs the request.
        created = float(redditor.created_utc)
        return AuthorInfo(
            name=name,
            created_utc=created,
            comment_karma=int(getattr(redditor, "comment_karma", 0) or 0),
            link_karma=int(getattr(redditor, "link_karma", 0) or 0),
        )

    def _heartbeat(self) -> None:
        path = self.config.state_path.parent / "heartbeat"
        try:
            path.write_text(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), encoding="utf-8")
        except OSError:
            log.warning("could not write heartbeat file", exc_info=True)

    def _interruptible_sleep(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not self.stopped and time.monotonic() < deadline:
            self.sleep(min(0.5, deadline - time.monotonic()))

    def _install_signals(self) -> None:
        def stop(signum, _frame) -> None:
            log.info("received signal %s; finishing the current step", signum)
            self.stopped = True

        signal.signal(signal.SIGINT, stop)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, stop)
