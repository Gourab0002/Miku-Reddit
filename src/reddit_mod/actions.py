"""Moderator actions. Dry-run records the action and does not call Reddit."""

from __future__ import annotations

from dataclasses import dataclass

from reddit_mod.items import Item


REPLY_LIMIT = 10000
MOD_NOTE_LIMIT = 100
BAN_MESSAGE_LIMIT = 1000
BAN_NOTE_LIMIT = 300


@dataclass
class ActionResult:
    ok: bool
    detail: str
    error: str | None = None
    transient: bool = False
    skipped: bool = False

    @classmethod
    def success(cls, detail: str) -> "ActionResult":
        return cls(ok=True, detail=detail)

    @classmethod
    def skip(cls, detail: str) -> "ActionResult":
        return cls(ok=True, detail=detail, skipped=True)

    @classmethod
    def failure(cls, error: str, *, transient: bool = False) -> "ActionResult":
        return cls(ok=False, detail="", error=error, transient=transient)


class ActionExecutor:
    def __init__(self, reddit, *, dry_run: bool, me: str | None = None):
        self.reddit = reddit
        self.dry_run = dry_run
        # The bot's username. Used to look for a reply that a timed-out request already posted.
        self.me = me

    def execute(self, name: str, spec: dict, item: Item, *, retry: bool = False) -> ActionResult:
        """Run one action. ``retry`` means an earlier attempt failed with a transient error."""
        handler = getattr(self, f"_do_{name}", None)
        if handler is None:
            return ActionResult.failure(f"unknown action {name}")
        try:
            if retry and name == "reply" and not self.dry_run and self._already_replied(item):
                return ActionResult.success("reply already posted by an earlier attempt")
            return handler(spec, item)
        except Exception as exc:
            return ActionResult.failure(str(exc), transient=_transient(exc))

    def _already_replied(self, item: Item) -> bool:
        """A reply request can time out after Reddit posted it, and prawcore resends it.

        Look through the bot's newest comments for one whose parent is this item.
        """
        if not self.me or item.kind not in {"submission", "comment"}:
            return False
        for comment in self.reddit.redditor(self.me).comments.new(limit=100):
            if str(getattr(comment, "parent_id", "")) == item.id:
                return True
        return False

    def _do_approve(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._content_only(item, "approve")):
            return reason
        return self._call(item, "approve", lambda: item.raw.mod.approve())

    def _do_remove(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._content_only(item, "remove")):
            return reason
        note = str(spec.get("mod_note") or "")[:MOD_NOTE_LIMIT]
        reason_id = spec.get("reason_id") or None
        spam = bool(spec.get("spam", False))
        detail = f"spam={spam} note={note}"

        def run() -> None:
            kwargs = {"spam": spam, "mod_note": note}
            if reason_id:
                kwargs["reason_id"] = str(reason_id)
            item.raw.mod.remove(**kwargs)

        return self._call(item, "remove", run, detail=detail)

    def _do_lock(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._content_only(item, "lock")):
            return reason
        return self._call(item, "lock", lambda: item.raw.mod.lock())

    def _do_unlock(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._content_only(item, "unlock")):
            return reason
        return self._call(item, "unlock", lambda: item.raw.mod.unlock())

    def _do_ignore_reports(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._content_only(item, "ignore_reports")):
            return reason
        return self._call(item, "ignore reports", lambda: item.raw.mod.ignore_reports())

    def _do_reply(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._content_only(item, "reply")):
            return reason
        text = render(str(spec.get("text") or ""), item)[:REPLY_LIMIT]
        distinguish = bool(spec.get("distinguish"))
        sticky = bool(spec.get("sticky"))
        lock = bool(spec.get("lock"))

        if self.dry_run:
            return ActionResult.success(text[:120])
        try:
            new = item.raw.reply(text)
        except Exception as exc:
            return ActionResult.failure(str(exc), transient=_transient(exc))
        # The reply is already public. A later distinguish or lock failure must
        # not make the whole action retry, or Miku posts the same reply again.
        problems: list[str] = []
        if distinguish or sticky:
            try:
                new.mod.distinguish(how="yes", sticky=sticky)
            except Exception as exc:
                problems.append(f"distinguish failed: {exc}")
        if lock:
            try:
                new.mod.lock()
            except Exception as exc:
                problems.append(f"lock failed: {exc}")
        detail = text[:120]
        if problems:
            detail = f"{detail}; {'; '.join(problems)}"[:500]
        return ActionResult.success(detail)

    def _do_flair(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._submission_only(item, "flair")):
            return reason
        text = render(str(spec.get("text") or ""), item)
        css_class = str(spec.get("css_class") or "")
        template_id = spec.get("template_id") or None

        def run() -> None:
            kwargs = {"text": text, "css_class": css_class}
            if template_id:
                kwargs["flair_template_id"] = str(template_id)
            item.raw.mod.flair(**kwargs)

        return self._call(item, "flair", run, detail=text[:80])

    def _do_nsfw(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._submission_only(item, "nsfw")):
            return reason
        return self._call(item, "mark nsfw", lambda: item.raw.mod.nsfw())

    def _do_sfw(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._submission_only(item, "sfw")):
            return reason
        return self._call(item, "mark sfw", lambda: item.raw.mod.sfw())

    def _do_spoiler(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._submission_only(item, "spoiler")):
            return reason
        return self._call(item, "mark spoiler", lambda: item.raw.mod.spoiler())

    def _do_unspoiler(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._submission_only(item, "unspoiler")):
            return reason
        return self._call(item, "clear spoiler", lambda: item.raw.mod.unspoiler())

    def _do_sticky(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._submission_only(item, "sticky")):
            return reason
        state = bool(spec.get("state", True))
        bottom = bool(spec.get("bottom", False))
        return self._call(
            item,
            "sticky" if state else "unsticky",
            lambda: item.raw.mod.sticky(state=state, bottom=bottom),
        )

    def _do_contest_mode(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._submission_only(item, "contest_mode")):
            return reason
        state = bool(spec.get("state", True))
        return self._call(
            item,
            "contest mode",
            lambda: item.raw.mod.contest_mode(state=state),
        )

    def _do_suggested_sort(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._submission_only(item, "suggested_sort")):
            return reason
        sort = str(spec.get("sort"))
        return self._call(item, f"suggested sort {sort}", lambda: item.raw.mod.suggested_sort(sort=sort))

    def _do_report(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._content_only(item, "report")):
            return reason
        text = render(str(spec.get("reason") or ""), item)[:100]
        return self._call(item, "report", lambda: item.raw.report(text), detail=text)

    def _do_ban(self, spec: dict, item: Item) -> ActionResult:
        if not item.author:
            # A deleted account cannot be banned. Retrying will not change that.
            return ActionResult.skip("skipped: ban needs an author, and this one is deleted")
        if not item.subreddit:
            return ActionResult.failure("ban skipped because the subreddit is missing")
        permanent = bool(spec.get("permanent"))
        duration = None if permanent else int(spec["duration_days"])
        message = render(str(spec.get("message") or ""), item)[:BAN_MESSAGE_LIMIT]
        note = render(str(spec.get("note") or ""), item)[:BAN_NOTE_LIMIT]
        reason = str(spec.get("reason") or "")[:100]
        length = "permanent" if permanent else f"{duration} days"

        def run() -> None:
            kwargs: dict[str, str | int] = {
                "ban_reason": reason,
                "ban_message": message,
                "note": note,
            }
            if duration is not None:
                kwargs["duration"] = duration
            self.reddit.subreddit(item.subreddit).banned.add(item.author, **kwargs)

        return self._call(item, f"ban {item.author} ({length})", run)

    def _do_unban(self, spec: dict, item: Item) -> ActionResult:
        if not item.author:
            return ActionResult.skip("skipped: unban needs an author, and this one is deleted")
        if not item.subreddit:
            return ActionResult.failure("unban skipped because the subreddit is missing")

        def run() -> None:
            self.reddit.subreddit(item.subreddit).banned.remove(item.author)

        return self._call(item, f"unban {item.author}", run)

    def _do_modmail_reply(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._modmail_only(item, "modmail_reply")):
            return reason
        body = render(str(spec.get("body") or ""), item)[:REPLY_LIMIT]
        internal = bool(spec.get("internal", False))
        author_hidden = bool(spec.get("author_hidden", False))

        def run() -> None:
            item.raw.reply(body=body, author_hidden=author_hidden, internal=internal)

        return self._call(item, "modmail reply", run, detail=body[:120])

    def _do_modmail_archive(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._modmail_only(item, "modmail_archive")):
            return reason
        return self._call(item, "archive modmail", lambda: item.raw.archive())

    def _do_modmail_highlight(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._modmail_only(item, "modmail_highlight")):
            return reason
        return self._call(item, "highlight modmail", lambda: item.raw.highlight())

    def _do_modmail_unhighlight(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._modmail_only(item, "modmail_unhighlight")):
            return reason
        return self._call(item, "unhighlight modmail", lambda: item.raw.unhighlight())

    def _do_mute(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._modmail_only(item, "mute")):
            return reason
        days = int(spec.get("days", 3))
        return self._call(item, f"mute {days}d", lambda: item.raw.mute(num_days=days))

    def _do_unmute(self, spec: dict, item: Item) -> ActionResult:
        if (reason := self._modmail_only(item, "unmute")):
            return reason
        return self._call(item, "unmute", lambda: item.raw.unmute())

    def _call(self, item: Item, label: str, func, detail: str = "") -> ActionResult:
        if self.dry_run:
            return ActionResult.success(detail or label)
        func()
        return ActionResult.success(detail or label)

    def _content_only(self, item: Item, name: str) -> ActionResult | None:
        if item.kind not in {"submission", "comment"}:
            return ActionResult.skip(f"skipped: {name} applies to posts and comments")
        return None

    def _submission_only(self, item: Item, name: str) -> ActionResult | None:
        if item.kind != "submission":
            return ActionResult.skip(f"skipped: {name} applies to posts")
        return None

    def _modmail_only(self, item: Item, name: str) -> ActionResult | None:
        if item.kind != "modmail":
            return ActionResult.skip(f"skipped: {name} applies to modmail")
        return None


class _FormatMap(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render(template: str, item: Item) -> str:
    author = item.author or "[deleted]"
    values = _FormatMap(
        author=author,
        permalink=item.permalink,
        subreddit=item.subreddit,
        title=item.title,
        url=item.url,
        domain=item.domain,
        body=(item.body or "")[:500],
    )
    try:
        return template.format_map(values)
    except ValueError:
        return template


def _transient(exc: BaseException) -> bool:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return status == 429 or status >= 500
    return type(exc).__name__ in {"RequestException", "Timeout", "ServerError", "TooManyRequests"}
