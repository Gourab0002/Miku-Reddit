"""Load and validate config.yaml. Secrets stay in the environment."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from reddit_mod.rules import Rule, flag, parse_rules


class ConfigError(Exception):
    def __init__(self, messages: list[str]):
        self.messages = messages
        super().__init__("\n".join(messages))


PLACEHOLDER_SUBS = {"replace_me", "your_subreddit", "all", "popular"}
SUBREDDIT_NAME = re.compile(r"^[A-Za-z0-9_]{2,21}$")


@dataclass
class Streams:
    submissions: bool = True
    comments: bool = True
    modqueue: bool = True
    reports: bool = True
    modmail: bool = True
    edited: bool = True


@dataclass
class Config:
    name: str
    user_agent: str
    dry_run: bool
    subreddits: list[str]
    streams: Streams
    rules: list[Rule]
    state_path: Path
    log_level: str
    log_path: Path | None
    idle_sleep_seconds: float
    queue_poll_seconds: float
    delay_seconds: float
    max_actions_per_hour: int
    modmail_max_age_hours: float
    startup_limit: int
    queue_poll_limit: int
    drain_modqueue: bool
    drain_reports: bool
    drain_modmail: bool

    @property
    def enabled_rules(self) -> list[Rule]:
        return [rule for rule in self.rules if rule.enabled]


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines. Existing environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def find_config_path(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get("REDDIT_MOD_CONFIG")
    if env:
        return Path(env)
    return Path("config.yaml")


def load_config(path: Path) -> Config:
    if not path.is_file():
        raise ConfigError(
            [
                f"Config file not found: {path}",
                "Copy config.example.yaml to config.yaml and edit it.",
            ]
        )
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError([f"Could not parse {path}: {exc}"]) from exc
    if not isinstance(raw, dict):
        raise ConfigError(["The config file must be a mapping"])
    return parse_config(raw, base_dir=path.parent)


def parse_config(raw: dict, base_dir: Path | None = None) -> Config:
    errors: list[str] = []
    base_dir = base_dir or Path(".")
    bot = raw.get("bot") or {}
    if not isinstance(bot, dict):
        errors.append("bot must be a mapping")
        bot = {}
    name = str(bot.get("name") or "Miku").strip()
    if not name:
        errors.append("bot.name must not be empty")
    user_agent = str(os.environ.get("REDDIT_USER_AGENT") or bot.get("user_agent") or "").strip()
    folded = user_agent.lower()
    if (
        len(user_agent) < 12
        or "replace_me" in folded
        or "replace_username" in folded
        or "yourname" in folded
    ):
        errors.append(
            "bot.user_agent must identify this bot and its operator, "
            "for example: linux:miku:1.0.0 (by /u/SomeAccount)"
        )
    dry_run = flag(bot.get("dry_run", True), "bot.dry_run", errors)
    subreddits = _subreddits(raw.get("subreddits"), errors)
    streams = _streams(raw.get("streams") or {}, errors)
    rules = parse_rules(raw.get("rules") or [], errors)
    state = raw.get("state") or {}
    log = raw.get("log") or {}
    startup = raw.get("startup") or {}
    if not isinstance(state, dict):
        errors.append("state must be a mapping")
        state = {}
    if not isinstance(log, dict):
        errors.append("log must be a mapping")
        log = {}
    if not isinstance(startup, dict):
        errors.append("startup must be a mapping")
        startup = {}
    state_path = _path(base_dir, state.get("path") or "data/state.sqlite")
    log_path_raw = log.get("path", "data/miku.log")
    log_path = None if log_path_raw in (None, "", False) else _path(base_dir, str(log_path_raw))
    log_level = str(log.get("level") or "INFO").upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        errors.append("log.level must be DEBUG, INFO, WARNING, or ERROR")
    idle = _number(bot.get("idle_sleep_seconds", 2), "bot.idle_sleep_seconds", errors, minimum=0.5)
    poll = _number(bot.get("queue_poll_seconds", 30), "bot.queue_poll_seconds", errors, minimum=10)
    delay = _number(bot.get("delay_seconds", 1), "bot.delay_seconds", errors, minimum=0)
    cap = bot.get("max_actions_per_hour", 120)
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0:
        errors.append("bot.max_actions_per_hour must be an integer of 0 or more")
        cap = 120
    modmail_age = _number(
        bot.get("modmail_max_age_hours", 48),
        "bot.modmail_max_age_hours",
        errors,
        minimum=0,
    )
    limit = startup.get("limit", 100)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
        errors.append("startup.limit must be an integer from 1 to 1000")
        limit = 100
    poll_limit = bot.get("queue_poll_limit", 100)
    if not isinstance(poll_limit, int) or isinstance(poll_limit, bool) or not 1 <= poll_limit <= 1000:
        errors.append("bot.queue_poll_limit must be an integer from 1 to 1000")
        poll_limit = 100
    drains = {
        key: flag(startup.get(key, True), f"startup.{key}", errors)
        for key in ("drain_modqueue", "drain_reports", "drain_modmail")
    }
    if errors:
        raise ConfigError(errors)
    return Config(
        name=name,
        user_agent=user_agent,
        dry_run=dry_run,
        subreddits=subreddits,
        streams=streams,
        rules=rules,
        state_path=state_path,
        log_level=log_level,
        log_path=log_path,
        idle_sleep_seconds=idle,
        queue_poll_seconds=poll,
        delay_seconds=delay,
        max_actions_per_hour=cap,
        modmail_max_age_hours=modmail_age,
        startup_limit=limit,
        queue_poll_limit=poll_limit,
        drain_modqueue=drains["drain_modqueue"],
        drain_reports=drains["drain_reports"],
        drain_modmail=drains["drain_modmail"],
    )


def _subreddits(raw, errors: list[str]) -> list[str]:
    if not isinstance(raw, list) or not raw:
        errors.append("subreddits must list at least one community")
        return []
    names: list[str] = []
    for value in raw:
        name = str(value).strip()
        if name.lower().startswith("r/"):
            name = name[2:]
        lowered = name.lower()
        if lowered in PLACEHOLDER_SUBS:
            errors.append(f"replace the placeholder subreddit name: {name}")
            continue
        if lowered == "mod":
            names.append(lowered)
            continue
        if SUBREDDIT_NAME.fullmatch(name) is None:
            errors.append(f"invalid subreddit name: {name}")
            continue
        names.append(name)
    if "mod" in names and len(names) > 1:
        errors.append("list specific communities, or the single name mod, not both")
    if not names and not any("placeholder" in error or "subreddits must" in error for error in errors):
        errors.append("subreddits must list at least one community")
    return names


def _streams(raw, errors: list[str]) -> Streams:
    if not isinstance(raw, dict):
        errors.append("streams must be a mapping")
        return Streams()
    known = {"submissions", "comments", "modqueue", "reports", "modmail", "edited"}
    unknown = sorted(set(raw) - known)
    if unknown:
        errors.append(f"unknown stream {', '.join(unknown)}")
    streams = Streams(**{key: flag(raw.get(key, True), f"streams.{key}", errors) for key in sorted(known)})
    if not any(
        [
            streams.submissions,
            streams.comments,
            streams.modqueue,
            streams.reports,
            streams.modmail,
            streams.edited,
        ]
    ):
        errors.append("enable at least one stream")
    return streams


def _number(value, label: str, errors: list[str], *, minimum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) < minimum:
        errors.append(f"{label} must be a number of at least {minimum}")
        return minimum
    return float(value)


def _path(base: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return base / path