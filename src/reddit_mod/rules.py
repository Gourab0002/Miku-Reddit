"""Rule matching. Every condition on a rule is combined with AND."""

from __future__ import annotations

import hashlib
import json
import re
import string
from dataclasses import dataclass, field
from typing import Any, Pattern

from reddit_mod.items import AuthorInfo, Item, normalize_domain


AUTHOR_CONDITIONS = {
    "account_age_less_than_days",
    "account_age_greater_than_days",
    "combined_karma_less_than",
    "combined_karma_greater_than",
    "comment_karma_less_than",
    "link_karma_less_than",
}

KINDS = {"submission", "comment", "modmail"}
SOURCES = {"submission", "comment", "modqueue", "reports", "modmail", "edited"}

ALLOWED_ACTIONS = {
    "approve": set(),
    "remove": {"mod_note", "reason_id", "spam"},
    "lock": set(),
    "unlock": set(),
    "reply": {"text", "distinguish", "sticky", "lock"},
    "ignore_reports": set(),
    "flair": {"text", "css_class", "template_id"},
    "nsfw": set(),
    "sfw": set(),
    "spoiler": set(),
    "unspoiler": set(),
    "sticky": {"state", "bottom"},
    "contest_mode": {"state"},
    "suggested_sort": {"sort"},
    "ban": {"confirm", "permanent", "duration_days", "message", "note", "reason"},
    "unban": {"confirm"},
    "mute": {"days"},
    "unmute": set(),
    "modmail_reply": {"body", "internal", "author_hidden"},
    "modmail_archive": set(),
    "modmail_highlight": set(),
    "modmail_unhighlight": set(),
    "report": {"reason"},
}

# Placeholders that actions.render fills in.
PLACEHOLDERS = {"author", "subreddit", "permalink", "title", "url", "domain", "body"}
TEMPLATE_FIELDS = {
    "reply": ("text",),
    "flair": ("text",),
    "report": ("reason",),
    "ban": ("message", "note"),
    "modmail_reply": ("body",),
}
BOOLEAN_OPTIONS = {
    "remove": ("spam",),
    "reply": ("distinguish", "sticky", "lock"),
    "sticky": ("state", "bottom"),
    "contest_mode": ("state",),
    "modmail_reply": ("internal", "author_hidden"),
}
BOOLEAN_CONDITIONS = (
    "author_deleted",
    "is_self",
    "over_18",
    "removed",
    "approved",
    "locked",
    "modmail_is_internal",
    "modmail_from_participant",
)

SORTS = {"confidence", "top", "new", "controversial", "old", "random", "qa", "live"}
CONTENT_ACTIONS = {
    "approve",
    "remove",
    "lock",
    "unlock",
    "reply",
    "ignore_reports",
    "flair",
    "nsfw",
    "sfw",
    "spoiler",
    "unspoiler",
    "sticky",
    "contest_mode",
    "suggested_sort",
    "report",
}
SUBMISSION_ONLY = {"flair", "nsfw", "sfw", "spoiler", "unspoiler", "sticky", "contest_mode", "suggested_sort"}
MODMAIL_ACTIONS = {
    "mute",
    "unmute",
    "modmail_reply",
    "modmail_archive",
    "modmail_highlight",
    "modmail_unhighlight",
    "ban",
    "unban",
}


@dataclass
class Action:
    name: str
    spec: dict[str, Any]
    index: int

    def fingerprint(self) -> str:
        payload = json.dumps({"name": self.name, "spec": self.spec}, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode()).hexdigest()[:16]


@dataclass
class Rule:
    name: str
    enabled: bool
    on: frozenset[str]
    match_all: bool
    stop_after_match: bool
    conditions: dict[str, Any]
    patterns: dict[str, Pattern[str] | list[Pattern[str]]] = field(default_factory=dict)
    actions: list[Action] = field(default_factory=list)

    @property
    def needs_author(self) -> bool:
        return any(key in self.conditions for key in AUTHOR_CONDITIONS)

    def applies_to(self, item: Item) -> bool:
        return item.kind in self.on or item.source in self.on

    def matches(self, item: Item, author: AuthorInfo | None, now: float) -> bool:
        if not self.enabled or not self.applies_to(item):
            return False
        for key, expected in self.conditions.items():
            if not _condition(key, expected, self.patterns, item, author, now):
                return False
        return True


def _condition(
    key: str,
    expected: Any,
    patterns: dict[str, Pattern[str] | list[Pattern[str]]],
    item: Item,
    author: AuthorInfo | None,
    now: float,
) -> bool:
    if key == "title_regex":
        return _search(patterns[key], item.title)
    if key == "body_regex":
        return _search(patterns[key], item.body)
    if key == "title_or_body_regex":
        return _search(patterns[key], f"{item.title}\n{item.body}")
    if key == "any_regex":
        return _search(patterns[key], f"{item.title}\n{item.body}")
    if key == "domain_in":
        # Comments and self posts have no link domain. An empty value must not match them.
        if not item.domain:
            return False
        return item.domain in {normalize_domain(str(value)) for value in expected if normalize_domain(str(value))}
    if key == "domain_regex":
        if not item.domain:
            return False
        return _search(patterns[key], item.domain)
    if key == "link_flair_in":
        return item.link_flair_text.lower() in {str(value).lower() for value in expected}
    if key == "author_is":
        if not item.author:
            return False
        return item.author.lower() in {str(value).lower() for value in expected}
    if key == "author_deleted":
        return (item.author is None) is bool(expected)
    if key == "is_self":
        return item.is_self is bool(expected)
    if key == "over_18":
        return item.over_18 is bool(expected)
    if key == "removed":
        return item.removed is bool(expected)
    if key == "approved":
        return item.approved is bool(expected)
    if key == "locked":
        return item.locked is bool(expected)
    if key == "report_count_at_least":
        return item.report_count >= int(expected)
    if key == "modmail_subject_regex":
        return _search(patterns[key], item.title)
    if key == "modmail_body_regex":
        return _search(patterns[key], item.body)
    if key == "modmail_is_internal":
        return item.modmail_internal is bool(expected)
    if key == "modmail_from_participant":
        return item.modmail_from_participant is bool(expected)
    if key == "account_age_less_than_days":
        age = _age(author, now)
        return age is not None and age < float(expected)
    if key == "account_age_greater_than_days":
        age = _age(author, now)
        return age is not None and age > float(expected)
    if key == "combined_karma_less_than":
        karma = None if author is None else author.combined_karma
        return karma is not None and karma < int(expected)
    if key == "combined_karma_greater_than":
        karma = None if author is None else author.combined_karma
        return karma is not None and karma > int(expected)
    if key == "comment_karma_less_than":
        karma = None if author is None else author.comment_karma
        return karma is not None and karma < int(expected)
    if key == "link_karma_less_than":
        karma = None if author is None else author.link_karma
        return karma is not None and karma < int(expected)
    raise KeyError(key)


def _age(author: AuthorInfo | None, now: float) -> float | None:
    if author is None or author.fetch_failed:
        return None
    return author.age_days(now)


def _search(pattern: Pattern[str] | list[Pattern[str]], text: str) -> bool:
    if isinstance(pattern, list):
        return any(item.search(text) for item in pattern)
    return pattern.search(text or "") is not None


def flag(value: Any, label: str, errors: list[str]) -> bool:
    """Accept only a real YAML boolean. A quoted "false" is a string, and bool("false") is True."""
    if isinstance(value, bool):
        return value
    errors.append(f"{label} must be true or false, not {value!r}")
    return False


def template_errors(template: str) -> list[str]:
    """Return problems with a reply template. Only the documented placeholders are allowed."""
    try:
        fields = list(string.Formatter().parse(template))
    except ValueError as exc:
        return [f"has a broken placeholder ({exc}); write {{{{ or }}}} for a literal brace"]
    problems: list[str] = []
    allowed = ", ".join("{" + name + "}" for name in sorted(PLACEHOLDERS))
    for _literal, name, spec, conversion in fields:
        if name is None:
            continue
        if name not in PLACEHOLDERS or spec or conversion:
            shown = "{" + name + (f"!{conversion}" if conversion else "") + (f":{spec}" if spec else "") + "}"
            problems.append(f"has an unsupported placeholder {shown}; use {allowed}")
    return problems


def parse_rules(raw_rules: list[Any], errors: list[str]) -> list[Rule]:
    rules: list[Rule] = []
    seen: set[str] = set()
    if not isinstance(raw_rules, list):
        errors.append("rules must be a list")
        return rules
    for index, raw in enumerate(raw_rules, start=1):
        label = f"rules[{index}]"
        if not isinstance(raw, dict):
            errors.append(f"{label} must be a mapping")
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            errors.append(f"{label} needs a name")
            label = f"{label} (unnamed)"
        elif name in seen:
            errors.append(f"duplicate rule name: {name}")
        else:
            seen.add(name)
            label = f"rule {name}"
        # PyYAML 1.1 reads an unquoted key "on" as the boolean True.
        if "on" in raw:
            on_raw = raw.get("on")
        elif True in raw:
            on_raw = raw.get(True)
        else:
            on_raw = None
        if not isinstance(on_raw, list) or not on_raw:
            errors.append(f"{label}: on must be a non-empty list")
            on: frozenset[str] = frozenset()
        else:
            on = frozenset(str(value) for value in on_raw)
            unknown = sorted(on - KINDS - SOURCES)
            if unknown:
                errors.append(f"{label}: unknown target {', '.join(unknown)}")
        conditions = raw.get("when") or {}
        if not isinstance(conditions, dict):
            errors.append(f"{label}: when must be a mapping")
            conditions = {}
        match_all = flag(raw.get("match_all", False), f"{label}: match_all", errors)
        enabled = flag(raw.get("enabled", True), f"{label}: enabled", errors)
        stop_after_match = flag(raw.get("stop_after_match", True), f"{label}: stop_after_match", errors)
        if not conditions and not match_all:
            errors.append(f"{label}: add a when condition, or set match_all: true")
        patterns, condition_errors = _compile_conditions(label, conditions)
        errors.extend(condition_errors)
        actions = _parse_actions(label, raw.get("actions"), on, conditions, errors)
        rules.append(
            Rule(
                name=name or label,
                enabled=enabled,
                on=on,
                match_all=match_all,
                stop_after_match=stop_after_match,
                conditions=conditions,
                patterns=patterns,
                actions=actions,
            )
        )
    return rules


def _compile_conditions(
    label: str, conditions: dict[str, Any]
) -> tuple[dict[str, Pattern[str] | list[Pattern[str]]], list[str]]:
    errors: list[str] = []
    patterns: dict[str, Pattern[str] | list[Pattern[str]]] = {}
    known = AUTHOR_CONDITIONS | {
        "title_regex",
        "body_regex",
        "title_or_body_regex",
        "any_regex",
        "domain_in",
        "domain_regex",
        "link_flair_in",
        "author_is",
        "author_deleted",
        "is_self",
        "over_18",
        "removed",
        "approved",
        "locked",
        "report_count_at_least",
        "modmail_subject_regex",
        "modmail_body_regex",
        "modmail_is_internal",
        "modmail_from_participant",
    }
    for key in conditions:
        if key not in known:
            errors.append(f"{label}: unknown condition {key}")
    for key in ("title_regex", "body_regex", "title_or_body_regex", "domain_regex", "modmail_subject_regex", "modmail_body_regex"):
        if key in conditions:
            compiled = _compile(label, key, conditions[key], errors)
            if compiled is not None:
                patterns[key] = compiled
    if "any_regex" in conditions:
        values = conditions["any_regex"]
        compiled_list: list[Pattern[str]] = []
        if not isinstance(values, list) or not values:
            errors.append(f"{label}: any_regex must be a non-empty list")
        else:
            for pattern in values:
                compiled = _compile(label, "any_regex", pattern, errors)
                if compiled is not None:
                    compiled_list.append(compiled)
            patterns["any_regex"] = compiled_list
    for key in ("domain_in", "link_flair_in", "author_is"):
        if key in conditions and (not isinstance(conditions[key], list) or not conditions[key]):
            errors.append(f"{label}: {key} must be a non-empty list")
    for key in ("report_count_at_least", "combined_karma_less_than", "combined_karma_greater_than", "comment_karma_less_than", "link_karma_less_than"):
        if key in conditions and (isinstance(conditions[key], bool) or not isinstance(conditions[key], int)):
            errors.append(f"{label}: {key} must be an integer")
    for key in ("account_age_less_than_days", "account_age_greater_than_days"):
        value = conditions.get(key)
        if key in conditions and (isinstance(value, bool) or not isinstance(value, (int, float))):
            errors.append(f"{label}: {key} must be a number")
    for key in BOOLEAN_CONDITIONS:
        if key in conditions:
            flag(conditions[key], f"{label}: {key}", errors)
    return patterns, errors


def _compile(label: str, key: str, pattern: Any, errors: list[str]) -> Pattern[str] | None:
    if not isinstance(pattern, str) or not pattern:
        errors.append(f"{label}: {key} must be a regex string")
        return None
    try:
        return re.compile(pattern)
    except re.error as exc:
        errors.append(f"{label}: {key} is not a valid regex ({exc})")
        return None


def _parse_actions(
    label: str,
    raw_actions: Any,
    on: frozenset[str],
    conditions: dict[str, Any],
    errors: list[str],
) -> list[Action]:
    actions: list[Action] = []
    if not isinstance(raw_actions, list) or not raw_actions:
        errors.append(f"{label}: actions must be a non-empty list")
        return actions
    targets_content = bool(on & ({"submission", "comment", "modqueue", "reports", "edited"}))
    targets_modmail = "modmail" in on
    for index, raw in enumerate(raw_actions):
        spec: Any
        if isinstance(raw, str):
            name, spec = raw, {}
        elif isinstance(raw, dict) and len(raw) == 1:
            name, spec = next(iter(raw.items()))
            if spec is None:
                spec = {}
        else:
            errors.append(f"{label}: action {index + 1} must be a name or a single-key mapping")
            continue
        name = str(name)
        if name not in ALLOWED_ACTIONS:
            errors.append(f"{label}: unknown action {name}")
            continue
        if not isinstance(spec, dict):
            errors.append(f"{label}: {name} options must be a mapping")
            continue
        unknown = sorted(set(spec) - ALLOWED_ACTIONS[name])
        if unknown:
            errors.append(f"{label}: {name} has unknown option {', '.join(unknown)}")
        _validate_action(label, name, spec, errors)
        if name in CONTENT_ACTIONS and not targets_content:
            errors.append(f"{label}: {name} needs on to include submission, comment, modqueue, reports, or edited")
        if name in SUBMISSION_ONLY and on.isdisjoint({"submission", "modqueue", "reports", "edited"}):
            errors.append(f"{label}: {name} only applies to submissions")
        if name in MODMAIL_ACTIONS and name not in {"ban", "unban"} and not targets_modmail:
            errors.append(f"{label}: {name} needs on to include modmail")
        actions.append(Action(name=name, spec=spec, index=index))
    replies = [action for action in actions if action.name in {"modmail_reply", "mute"}]
    if replies and not conditions.get("modmail_from_participant"):
        errors.append(
            f"{label}: modmail_reply and mute require when.modmail_from_participant: true "
            "so a reply cannot answer itself"
        )
    return actions


def _validate_action(label: str, name: str, spec: dict[str, Any], errors: list[str]) -> None:
    if name == "reply" and not str(spec.get("text") or "").strip():
        errors.append(f"{label}: reply needs text")
    if name == "modmail_reply" and not str(spec.get("body") or "").strip():
        errors.append(f"{label}: modmail_reply needs body")
    if name == "report" and not str(spec.get("reason") or "").strip():
        errors.append(f"{label}: report needs reason")
    if name == "flair" and not str(spec.get("text") or "").strip() and not spec.get("template_id"):
        errors.append(f"{label}: flair needs text or template_id")
    if name == "suggested_sort" and spec.get("sort") not in SORTS:
        errors.append(f"{label}: suggested_sort must be one of {', '.join(sorted(SORTS))}")
    if name in {"ban", "unban"} and spec.get("confirm") is not True:
        errors.append(f"{label}: {name} requires confirm: true")
    if name == "ban":
        permanent = spec.get("permanent")
        if permanent is True:
            return
        if permanent is not False:
            errors.append(f"{label}: ban requires permanent: true or permanent: false")
            return
        days = spec.get("duration_days")
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 999:
            errors.append(f"{label}: a temporary ban needs duration_days between 1 and 999")
    if name == "mute":
        days = spec.get("days", 3)
        if days not in {3, 7, 28}:
            errors.append(f"{label}: mute days must be 3, 7, or 28")
    if name == "remove" and "mod_note" in spec and len(str(spec.get("mod_note") or "")) > 100:
        errors.append(f"{label}: remove.mod_note must be 100 characters or fewer")
    for key in BOOLEAN_OPTIONS.get(name, ()):
        if key in spec:
            flag(spec[key], f"{label}: {name}.{key}", errors)
    for key in TEMPLATE_FIELDS.get(name, ()):
        if key in spec:
            for problem in template_errors(str(spec[key] or "")):
                errors.append(f"{label}: {name}.{key} {problem}")
