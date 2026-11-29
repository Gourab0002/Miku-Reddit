"""Decide which rules match an item and run their actions once."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

from reddit_mod.actions import ActionExecutor
from reddit_mod.items import AuthorInfo, Item
from reddit_mod.rules import Rule
from reddit_mod.state import State

log = logging.getLogger("reddit_mod")

PERMANENT_RETRY = timedelta(minutes=15)
AUTHOR_CACHE_LIMIT = 5000

AuthorLoader = Callable[[str], AuthorInfo | None]


class Engine:
    def __init__(
        self,
        *,
        rules: list[Rule],
        executor: ActionExecutor,
        state: State,
        authors: AuthorLoader,
        dry_run: bool,
        max_actions_per_hour: int,
        modmail_max_age_hours: float = 48,
        me: str | None = None,
        now: Callable[[], datetime] | None = None,
    ):
        self.rules = [rule for rule in rules if rule.enabled]
        self.executor = executor
        self.state = state
        self.authors = authors
        self.dry_run = dry_run
        self.max_actions_per_hour = max_actions_per_hour
        self.modmail_max_age_hours = modmail_max_age_hours
        self.me = me.lower() if me else None
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.acted = 0
        self.errors = 0
        self.needs_retry = False
        self.retry_delay = PERMANENT_RETRY
        self.moderators: Callable[[str], set[str] | None] | None = None
        self._author_cache: dict[str, tuple[float, AuthorInfo]] = {}
        self.author_ttl_seconds = 3600.0

    def handle(self, item: Item) -> int:
        """Run matching rules. Returns how many rules ran."""
        self.needs_retry = False
        self.retry_delay = PERMANENT_RETRY
        if self._is_own_content(item) or self._is_other_moderator(item) or not self._fresh_enough(item):
            return 0
        attempted = 0
        author: AuthorInfo | None = None
        author_loaded = False
        if self._author_required(item):
            author = self._author(item)
            author_loaded = True
            if author is not None and author.fetch_failed:
                # An age or karma rule must not pass just because the account lookup failed.
                self._mark_retry(timedelta(seconds=30))
                return 0
        for rule in self.rules:
            if not rule.applies_to(item):
                continue
            if rule.needs_author and not author_loaded:
                author = self._author(item)
                author_loaded = True
            if not rule.matches(item, author, self._now().timestamp()):
                continue
            unsettled = [action for action in rule.actions if not self._succeeded(item, rule.name, action)]
            if not unsettled:
                if rule.stop_after_match:
                    break
                continue
            if self._done(item, rule.name, unsettled[0]):
                # The next action is the one that failed. Do not run anything after it.
                self._mark_retry(PERMANENT_RETRY)
                if rule.stop_after_match:
                    break
                continue
            if self._over_cap():
                self._mark_retry(timedelta(seconds=60))
                log.warning(
                    "hourly action cap reached (%s); skipping %s on %s",
                    self.max_actions_per_hour,
                    rule.name,
                    item.id,
                )
                break
            log.info("match %s on %s %s in r/%s", rule.name, item.kind, item.id, item.subreddit)
            outcome = self._run_rule(rule, item)
            attempted += 1
            if outcome == "transient":
                self._mark_retry(timedelta(seconds=30))
            elif outcome == "permanent":
                self._mark_retry(PERMANENT_RETRY)
            elif outcome == "cap":
                self._mark_retry(timedelta(seconds=60))
            if outcome in {"transient", "cap"} or rule.stop_after_match:
                break
        return attempted

    def _mark_retry(self, delay: timedelta) -> None:
        if not self.needs_retry or delay < self.retry_delay:
            self.retry_delay = delay
        self.needs_retry = True

    def _is_own_content(self, item: Item) -> bool:
        # A removal reply that matches the same rule would queue another reply.
        if item.kind not in {"submission", "comment"} or not self.me or not item.author:
            return False
        return item.author.lower() == self.me

    def _author_required(self, item: Item) -> bool:
        return any(rule.needs_author and rule.applies_to(item) for rule in self.rules)

    def _is_other_moderator(self, item: Item) -> bool:
        """Other moderators are left for a person to handle."""
        if self.moderators is None or not item.author or not item.subreddit:
            return False
        if self.me and item.author.lower() == self.me:
            return False
        names = self.moderators(item.subreddit)
        if names is None:
            return False
        return item.author.lower() in names

    def _fresh_enough(self, item: Item) -> bool:
        if item.kind != "modmail" or self.modmail_max_age_hours <= 0:
            return True
        if item.created_utc <= 0:
            log.debug("skipping modmail %s because it has no timestamp", item.id)
            return False
        age = self._now().timestamp() - item.created_utc
        if age > self.modmail_max_age_hours * 3600:
            log.debug("skipping modmail %s because it is older than the age window", item.id)
            return False
        return True

    def _run_rule(self, rule: Rule, item: Item) -> str:
        """Run one rule. Returns ok, transient, or permanent."""
        for action in rule.actions:
            if self._succeeded(item, rule.name, action):
                continue
            if self._done(item, rule.name, action):
                # This action failed and is still in cooldown. Later actions,
                # such as the public reply, wait until this one succeeds.
                return "permanent"
            if self._over_cap():
                return "cap"
            retry = self.state.had_transient_failure(
                item.dedupe_id,
                rule.name,
                action.index,
                dry_run=self.dry_run,
                fingerprint=action.fingerprint(),
            )
            result = self.executor.execute(action.name, action.spec, item, retry=retry)
            self.state.record(
                dedupe_id=item.dedupe_id,
                rule_name=rule.name,
                action_index=action.index,
                action=action.name,
                detail=result.detail or result.error or "",
                dry_run=self.dry_run,
                ok=result.ok,
                transient=result.transient,
                skipped=result.skipped,
                fingerprint=action.fingerprint(),
                error=result.error,
                created_at=self._now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
            prefix = "dry-run" if self.dry_run else "acted"
            if result.ok:
                if not result.skipped:
                    self.acted += 1
                log.info("%s %s %s on %s (%s)", prefix, action.name, rule.name, item.id, result.detail)
                continue
            self.errors += 1
            log.error("failed %s %s on %s: %s", action.name, rule.name, item.id, result.error)
            # Transient errors are retried. Permanent errors are stored so a
            # missing permission cannot hot-loop on the same item.
            return "transient" if result.transient else "permanent"
        return "ok"

    def _succeeded(self, item: Item, rule_name: str, action) -> bool:
        return self.state.action_succeeded(
            item.dedupe_id,
            rule_name,
            action.index,
            dry_run=self.dry_run,
            fingerprint=action.fingerprint(),
        )

    def _done(self, item: Item, rule_name: str, action) -> bool:
        cutoff = (self._now() - PERMANENT_RETRY).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self.state.action_done(
            item.dedupe_id,
            rule_name,
            action.index,
            dry_run=self.dry_run,
            fingerprint=action.fingerprint(),
            retry_failures_after=cutoff,
        )

    def _over_cap(self) -> bool:
        if self.dry_run or self.max_actions_per_hour <= 0:
            return False
        since = (self._now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self.state.count_ok_since(since, dry_run=False) >= self.max_actions_per_hour

    def _author(self, item: Item) -> AuthorInfo | None:
        if not item.author:
            return None
        key = item.author.lower()
        now = self._now().timestamp()
        cached = self._author_cache.get(key)
        if cached is not None and now - cached[0] < self.author_ttl_seconds:
            return cached[1]
        try:
            info = self.authors(item.author)
        except Exception:
            log.warning("could not load account u/%s", item.author, exc_info=True)
            info = AuthorInfo(item.author, None, None, None, fetch_failed=True)
            return info
        if info is not None:
            self._remember_author(key, now, info)
        return info

    def _remember_author(self, key: str, now: float, info: AuthorInfo) -> None:
        """Cache an account. Expired entries go first, then the oldest, so memory stays bounded."""
        self._author_cache.pop(key, None)
        self._author_cache[key] = (now, info)
        if len(self._author_cache) <= AUTHOR_CACHE_LIMIT:
            return
        for name, (loaded, _info) in list(self._author_cache.items()):
            if now - loaded >= self.author_ttl_seconds:
                del self._author_cache[name]
        while len(self._author_cache) > AUTHOR_CACHE_LIMIT:
            del self._author_cache[next(iter(self._author_cache))]
