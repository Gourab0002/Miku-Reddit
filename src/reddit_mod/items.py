"""Normalized view of a post, comment, or modmail conversation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass
class AuthorInfo:
    name: str
    created_utc: float | None
    comment_karma: int | None
    link_karma: int | None
    fetch_failed: bool = False

    @property
    def combined_karma(self) -> int | None:
        if self.comment_karma is None or self.link_karma is None:
            return None
        return self.comment_karma + self.link_karma

    def age_days(self, now: float) -> float | None:
        if self.created_utc is None:
            return None
        return (now - self.created_utc) / 86400.0


@dataclass
class Item:
    source: str
    kind: str
    id: str
    dedupe_id: str
    subreddit: str
    author: str | None
    title: str
    body: str
    domain: str
    url: str
    permalink: str
    created_utc: float
    report_count: int
    is_self: bool
    over_18: bool
    link_flair_text: str
    removed: bool
    approved: bool
    locked: bool
    modmail_internal: bool
    modmail_from_participant: bool
    raw: Any


# PRAW loads a missing attribute by calling the API. Reading __dict__ avoids that.
_LAZY_TYPES = {
    "Comment",
    "ModmailConversation",
    "ModmailMessage",
    "Redditor",
    "Submission",
    "Subreddit",
}
_MISSING = object()
AUTHOR_DELETED_CATEGORIES = {"deleted", "author"}


def normalize(obj: Any, source: str) -> Item:
    kind = _classify(obj, source)
    if kind == "modmail":
        return _from_modmail(obj)
    if kind == "submission":
        return _from_submission(obj, source)
    return _from_comment(obj, source)


def _classify(obj: Any, source: str) -> str:
    if source == "modmail" or type(obj).__name__ == "ModmailConversation":
        return "modmail"
    if type(obj).__name__ == "Submission" or source == "submission":
        return "submission"
    if type(obj).__name__ == "Comment" or source == "comment":
        return "comment"
    has_selftext = _field(obj, "selftext", _MISSING) is not _MISSING
    has_title = _field(obj, "title", _MISSING) is not _MISSING
    has_body = _field(obj, "body", _MISSING) is not _MISSING
    has_messages = _field(obj, "messages", _MISSING) is not _MISSING
    has_subject = _field(obj, "subject", _MISSING) is not _MISSING
    if has_messages and has_subject and not has_selftext:
        return "modmail"
    if has_selftext or (has_title and not has_body):
        return "submission"
    if has_body:
        return "comment"
    raise TypeError(f"Cannot normalize {type(obj).__name__} from {source}")


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read an attribute already present on the object.

    PRAW's ``__getattr__`` fetches the full object when a field is missing.
    Listing payloads already contain the fields the rules need.
    """
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    data = getattr(obj, "__dict__", None)
    if isinstance(data, dict) and name in data:
        return data[name]
    if type(obj).__name__ in _LAZY_TYPES:
        return default
    return getattr(obj, name, default)


def _author_name(obj: Any) -> str | None:
    author = _field(obj, "author")
    if author is None:
        return None
    if isinstance(author, str):
        return author or None
    name = _field(author, "name")
    return str(name) if name else None


def _subreddit_name(obj: Any) -> str:
    sub = _field(obj, "subreddit")
    if isinstance(sub, str):
        return sub
    display = _field(sub, "display_name") if sub is not None else None
    if display:
        return str(display)
    owner = _field(obj, "owner")
    owner_name = _field(owner, "display_name") if owner is not None else None
    if owner_name:
        return str(owner_name)
    if isinstance(owner, dict):
        return str(owner.get("display_name") or owner.get("name") or "")
    return ""


def _permalink(obj: Any) -> str:
    permalink = str(_field(obj, "permalink", "") or "")
    if not permalink:
        return ""
    if permalink.startswith("http://") or permalink.startswith("https://"):
        return permalink
    if not permalink.startswith("/"):
        permalink = "/" + permalink
    return "https://www.reddit.com" + permalink


def _report_count(obj: Any) -> int:
    value = _field(obj, "num_reports")
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _removed(obj: Any) -> bool:
    if _field(obj, "approved") or _field(obj, "approved_by"):
        return False
    if _field(obj, "removed"):
        return True
    if _field(obj, "banned_by"):
        return True
    # "deleted" and "author" mean the author deleted it. That is not a moderator or Reddit removal.
    category = _field(obj, "removed_by_category")
    return bool(category) and str(category) not in AUTHOR_DELETED_CATEGORIES


def _timestamp(value: Any) -> float:
    """Accept a unix time, a datetime, or a Reddit ISO timestamp."""
    if value is None or value == "":
        return 0.0
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip().replace("Z", "+00:00")
    if len(text) >= 5 and text[-5] in "+-" and text[-3] != ":":
        text = text[:-2] + ":" + text[-2:]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def normalize_domain(value: str | None) -> str:
    domain = (value or "").lower().strip().rstrip(".")
    if domain.startswith("www."):
        domain = domain[4:]
    return domain


def _fullname(obj: Any, prefix: str) -> str:
    name = _field(obj, "name")
    if isinstance(name, str) and name:
        return name
    id_ = str(_field(obj, "id", "") or "")
    if id_.startswith(("t1_", "t3_", "t4_")):
        return id_
    return f"{prefix}{id_}"


def _from_submission(obj: Any, source: str) -> Item:
    fullname = _fullname(obj, "t3_")
    title = str(_field(obj, "title", "") or "")
    body = str(_field(obj, "selftext", "") or "")
    is_self = bool(_field(obj, "is_self", False))
    domain = normalize_domain(str(_field(obj, "domain", "") or ""))
    # Self posts report a domain like "self.community", which is not a link domain.
    if is_self or domain.startswith("self."):
        domain = ""
    return Item(
        source=source,
        kind="submission",
        id=fullname,
        dedupe_id=fullname,
        subreddit=_subreddit_name(obj),
        author=_author_name(obj),
        title=title,
        body=body,
        domain=domain,
        url=str(_field(obj, "url", "") or ""),
        permalink=_permalink(obj),
        created_utc=_timestamp(_field(obj, "created_utc", 0)),
        report_count=_report_count(obj),
        is_self=is_self,
        over_18=bool(_field(obj, "over_18", False)),
        link_flair_text=str(_field(obj, "link_flair_text", "") or ""),
        removed=_removed(obj),
        approved=bool(_field(obj, "approved") or _field(obj, "approved_by")),
        locked=bool(_field(obj, "locked", False)),
        modmail_internal=False,
        modmail_from_participant=False,
        raw=obj,
    )


def _from_comment(obj: Any, source: str) -> Item:
    fullname = _fullname(obj, "t1_")
    return Item(
        source=source,
        kind="comment",
        id=fullname,
        dedupe_id=fullname,
        subreddit=_subreddit_name(obj),
        author=_author_name(obj),
        title="",
        body=str(_field(obj, "body", "") or ""),
        domain="",
        url=_permalink(obj),
        permalink=_permalink(obj),
        created_utc=_timestamp(_field(obj, "created_utc", 0)),
        report_count=_report_count(obj),
        is_self=False,
        over_18=False,
        link_flair_text="",
        removed=_removed(obj),
        approved=bool(_field(obj, "approved") or _field(obj, "approved_by")),
        locked=bool(_field(obj, "locked", False)),
        modmail_internal=False,
        modmail_from_participant=False,
        raw=obj,
    )


def _message_list(obj: Any) -> list[Any]:
    messages = _field(obj, "messages") or []
    if isinstance(messages, dict):
        messages = list(messages.values())
    ordered = list(messages)
    ordered.sort(key=_message_time)
    return ordered


def _message_time(message: Any) -> float:
    return _timestamp(_field(message, "date") or _field(message, "created_utc") or 0)


def _message_id(message: Any) -> str:
    return str(_field(message, "id", "") or "")


def _message_body(message: Any) -> str:
    return str(_field(message, "body") or _field(message, "body_markdown") or "")


def _message_author(message: Any) -> str | None:
    return _author_name(message)


def _participant_name(obj: Any) -> str | None:
    participant = _field(obj, "participant")
    if participant is None:
        participant = _field(obj, "user")
    if participant is None:
        return None
    if isinstance(participant, str):
        return participant or None
    if isinstance(participant, dict):
        name = participant.get("name")
        return str(name) if name else None
    name = _field(participant, "name")
    return str(name) if name else None


def _from_modmail(obj: Any) -> Item:
    convo_id = str(_field(obj, "id", "") or "")
    messages = _message_list(obj)
    last = messages[-1] if messages else None
    last_id = _message_id(last) if last is not None else ""
    participant = _participant_name(obj)
    last_author = _message_author(last) if last is not None else None
    from_participant = bool(
        participant and last_author and participant.lower() == last_author.lower()
    )
    internal_value = _field(obj, "is_internal", False)
    if isinstance(internal_value, str):
        internal = internal_value.lower() == "true"
    else:
        internal = bool(internal_value)
    subject = str(_field(obj, "subject", "") or "")
    body = _message_body(last) if last is not None else ""
    dedupe = f"modmail_{convo_id}_{last_id or 'none'}"
    permalink = f"https://mod.reddit.com/mail/all/{convo_id}" if convo_id else ""
    return Item(
        source="modmail",
        kind="modmail",
        id=convo_id,
        dedupe_id=dedupe,
        subreddit=_subreddit_name(obj),
        author=participant,
        title=subject,
        body=body,
        domain="",
        url=permalink,
        permalink=permalink,
        created_utc=_timestamp(_field(obj, "last_updated") or _field(obj, "created_utc") or 0),
        report_count=0,
        is_self=False,
        over_18=False,
        link_flair_text="",
        removed=False,
        approved=False,
        locked=False,
        modmail_internal=internal,
        modmail_from_participant=from_participant,
        raw=obj,
    )
