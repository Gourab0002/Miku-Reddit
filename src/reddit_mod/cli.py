"""Command line: run, check, rules, status."""

from __future__ import annotations

import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from reddit_mod import __version__
from reddit_mod.client import CredentialsError, build_reddit, missing_credentials
from reddit_mod.config import Config, ConfigError, find_config_path, load_config, load_dotenv


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="miku",
        description="Miku watches subreddits and takes the moderator actions you configured.",
    )
    parser.add_argument("command", nargs="?", default="run", choices=["run", "check", "rules", "status"])
    parser.add_argument("--config", help="Path to config.yaml")
    parser.add_argument("--limit", type=int, default=20, help="Rows to show for status")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Log actions and do not call them")
    mode.add_argument("--live", action="store_true", help="Perform actions even if config says dry_run")
    args = parser.parse_args(argv)

    load_dotenv(Path.cwd() / ".env")
    config_path = find_config_path(args.config)
    load_dotenv(config_path.parent / ".env")
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2) from None
    if args.dry_run:
        config.dry_run = True
    elif args.live:
        config.dry_run = False
    _setup_logging(config)

    if args.command == "rules":
        _print_rules(config)
        return
    if args.command == "status":
        _print_status(config, args.limit)
        return
    if missing_credentials():
        print(
            "Missing Reddit credentials. Copy .env.example to .env and fill in "
            + ", ".join(missing_credentials())
            + ".",
            file=sys.stderr,
        )
        raise SystemExit(2)
    try:
        reddit = build_reddit(config.user_agent)
    except CredentialsError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2) from None
    if args.command == "check":
        try:
            raise SystemExit(_check(config, reddit))
        except SystemExit:
            raise
        except Exception as exc:
            if is_login_error(exc):
                print(
                    "Reddit rejected this login. Check the username and password in .env.",
                    file=sys.stderr,
                )
                raise SystemExit(2) from exc
            raise
    from reddit_mod.lock import AlreadyRunning, InstanceLock
    from reddit_mod.runner import Runner

    lock = InstanceLock(config.state_path.with_name(config.state_path.name + ".lock"))
    try:
        lock.acquire()
    except AlreadyRunning as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2) from exc
    try:
        runner = Runner(config, reddit=reddit)
    except BaseException:
        lock.release()
        raise
    try:
        try:
            code = runner.serve()
        except Exception as exc:
            if is_login_error(exc):
                print(
                    "Reddit rejected this login. Check the username and password in .env.",
                    file=sys.stderr,
                )
                raise SystemExit(2) from exc
            raise
        raise SystemExit(code)
    finally:
        runner.close()
        lock.release()


def is_login_error(exc: BaseException) -> bool:
    """A bad password or rejected token will not start working on the next restart."""
    if type(exc).__name__ in {"OAuthException", "InvalidToken"}:
        return True
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) == 401:
        return True
    return "invalid_grant" in str(exc).lower()


def _setup_logging(config: Config) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if config.log_path is not None:
        config.log_path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                config.log_path,
                maxBytes=5_000_000,
                backupCount=5,
                encoding="utf-8",
            )
        )
    logging.basicConfig(
        level=getattr(logging, config.log_level),
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )
    logging.getLogger("prawcore").setLevel(logging.WARNING)


def _print_rules(config: Config) -> None:
    print(f"{config.name} {__version__}")
    print(f"dry_run: {config.dry_run}")
    print("subreddits: " + ", ".join(config.subreddits))
    if not config.rules:
        print("no rules configured")
        return
    for rule in config.rules:
        state = "enabled" if rule.enabled else "disabled"
        actions = ", ".join(action.name for action in rule.actions)
        print(f"- {rule.name} [{state}] on {', '.join(sorted(rule.on))} -> {actions}")


def _print_status(config: Config, limit: int) -> None:
    from reddit_mod.state import State

    if not config.state_path.exists():
        print("no actions recorded yet")
        return
    state = State(config.state_path)
    try:
        rows = state.recent(max(1, limit))
    finally:
        state.close()
    if not rows:
        print("no actions recorded yet")
        return
    for row in rows:
        mode = "dry-run" if row["dry_run"] else "live"
        outcome = "ok" if row["ok"] else "failed"
        detail = row["error"] or row["detail"] or ""
        print(
            f"{row['created_at']}  {mode:7}  {outcome:6}  {row['action']:16}  "
            f"{row['rule_name']}  {row['dedupe_id']}  {detail}"
        )


def _check(config: Config, reddit) -> int:
    print(f"{config.name} {__version__}")
    me = reddit.user.me()
    me_name = getattr(me, "name", None) or str(me)
    print(f"authenticated as u/{me_name}")
    print(f"dry_run: {config.dry_run}")
    print(f"enabled rules: {len(config.enabled_rules)} / {len(config.rules)}")
    if not config.enabled_rules:
        print("warning: every rule is disabled, so a run will only watch")
    needed = _needed_permissions(config)
    problems = 0
    for name in config.subreddits:
        if name == "mod":
            print("r/mod means every community this account moderates")
            continue
        sub = reddit.subreddit(name)
        try:
            mods = list(sub.moderator(me_name))
        except Exception as exc:
            print(f"r/{name}: could not read the moderator list ({exc})")
            problems += 1
            continue
        entry = next(
            (mod for mod in mods if str(getattr(mod, "name", "")).lower() == me_name.lower()),
            None,
        )
        if entry is None:
            print(f"r/{name}: u/{me_name} is not a moderator")
            problems += 1
            continue
        perms = _permission_set(getattr(entry, "mod_permissions", []) or [])
        print(f"r/{name}: permissions {', '.join(sorted(perms)) or '(none)'}")
        if "all" in perms:
            continue
        missing = sorted(needed - perms)
        if missing:
            print(f"r/{name}: missing {', '.join(missing)} for the enabled rules")
            problems += 1
    heartbeat = config.state_path.parent / "heartbeat"
    if heartbeat.exists():
        print(f"last heartbeat: {heartbeat.read_text(encoding='utf-8').strip()}")
    return 1 if problems else 0


def _permission_set(raw) -> set[str]:
    if isinstance(raw, str):
        return {part.strip() for part in raw.split(",") if part.strip()}
    return {str(part) for part in raw}


def _needed_permissions(config: Config) -> set[str]:
    needed = {"posts"}
    for rule in config.enabled_rules:
        for action in rule.actions:
            if action.name == "flair":
                needed.add("flair")
            elif action.name in {"ban", "unban"}:
                needed.add("access")
            elif action.name.startswith("modmail") or action.name in {"mute", "unmute"}:
                needed.add("mail")
    if config.streams.modmail:
        needed.add("mail")
    return needed
