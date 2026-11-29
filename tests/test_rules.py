from datetime import datetime, timezone

from reddit_mod.items import AuthorInfo, normalize
from reddit_mod.rules import parse_rules

from helpers import comment, modmail, rule, submission

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc).timestamp()


def test_domain_and_regex_conditions():
    item = normalize(submission(domain="www.Bit.ly", title="Buy followers today"), "submission")
    assert item.domain == "bit.ly"
    assert rule(
        {
            "name": "domain",
            "on": ["submission"],
            "when": {"domain_in": ["www.bit.ly"]},
            "actions": ["remove"],
        }
    ).matches(item, None, NOW)
    comment_item = normalize(comment(body="see www.bit.ly"), "comment")
    assert not rule(
        {
            "name": "domain-on-comment",
            "on": ["comment"],
            "when": {"domain_in": ["bit.ly"]},
            "actions": ["remove"],
        }
    ).matches(comment_item, None, NOW)
    assert rule(
        {
            "name": "phrase",
            "on": ["submission", "comment"],
            "when": {"any_regex": ["(?i)\\bbuy followers\\b"]},
            "actions": ["remove"],
        }
    ).matches(item, None, NOW)


def test_new_account_requires_a_loaded_author():
    item = normalize(submission(), "submission")
    age_rule = rule(
        {
            "name": "new",
            "on": ["submission"],
            "when": {"account_age_less_than_days": 2, "combined_karma_less_than": 10},
            "actions": ["remove"],
        }
    )
    fresh = AuthorInfo("alice", NOW - 3600, 1, 1)
    old = AuthorInfo("alice", NOW - 10 * 86400, 1, 1)
    failed = AuthorInfo("alice", None, None, None, fetch_failed=True)
    assert age_rule.matches(item, fresh, NOW)
    assert not age_rule.matches(item, old, NOW)
    assert not age_rule.matches(item, failed, NOW)
    assert not age_rule.matches(item, None, NOW)


def test_report_rule_matches_queue_items_only_by_its_target():
    item = normalize(comment(num_reports=4), "reports")
    reports = rule(
        {
            "name": "reports",
            "on": ["reports"],
            "when": {"report_count_at_least": 3},
            "actions": ["remove"],
        }
    )
    assert reports.matches(item, None, NOW)
    assert not reports.matches(normalize(comment(num_reports=4), "comment"), None, NOW)


def test_modmail_rule_requires_the_participant_flag():
    incoming = normalize(modmail(), "modmail")
    appeal = rule(
        {
            "name": "appeal",
            "on": ["modmail"],
            "when": {
                "modmail_from_participant": True,
                "modmail_subject_regex": "(?i)ban appeal",
            },
            "actions": [{"modmail_reply": {"body": "got it"}}],
        }
    )
    assert appeal.matches(incoming, None, NOW)


def test_invalid_rules_are_rejected():
    errors: list[str] = []
    parse_rules(
        [
            {"name": "open", "on": ["submission"], "actions": ["remove"]},
            {
                "name": "bad-regex",
                "on": ["submission"],
                "when": {"title_regex": "("},
                "actions": ["remove"],
            },
            {
                "name": "ban",
                "on": ["comment"],
                "when": {"author_is": ["spammer"]},
                "actions": [{"ban": {"duration_days": 7}}],
            },
            {
                "name": "loop",
                "on": ["modmail"],
                "when": {"modmail_subject_regex": "hi"},
                "actions": [{"modmail_reply": {"body": "hi"}}],
            },
            {"name": "open", "on": ["nope"], "when": {"match_all": True}, "actions": ["approve"]},
            {
                "name": "mute",
                "on": ["modmail"],
                "when": {"modmail_from_participant": True},
                "actions": [{"mute": {"days": 10}}],
            },
        ],
        errors,
    )
    text = "\n".join(errors)
    assert "add a when condition" in text
    assert "not a valid regex" in text
    assert "confirm: true" in text
    assert "modmail_from_participant" in text
    assert "unknown target" in text
    assert "3, 7, or 28" in text


def test_match_all_must_be_explicit():
    errors: list[str] = []
    rules = parse_rules(
        [
            {
                "name": "everything",
                "on": ["modqueue"],
                "match_all": True,
                "actions": ["approve"],
            }
        ],
        errors,
    )
    assert errors == []
    assert rules[0].match_all is True
    assert rules[0].matches(normalize(submission(), "modqueue"), None, NOW)
