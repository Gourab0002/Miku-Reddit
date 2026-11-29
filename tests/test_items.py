from reddit_mod.items import normalize

from helpers import comment, modmail, submission


def test_submission_normalizes_domain_and_permalink():
    item = normalize(submission(), "submission")
    assert item.kind == "submission"
    assert item.id == "t3_post"
    assert item.domain == "example.com"
    assert item.permalink == "https://www.reddit.com/r/mysub/comments/post/hello/"
    assert item.author == "alice"
    assert item.subreddit == "mysub"


def test_comment_from_modqueue_keeps_source_and_kind():
    item = normalize(comment(author=None, num_reports=2), "modqueue")
    assert item.source == "modqueue"
    assert item.kind == "comment"
    assert item.author is None
    assert item.report_count == 2
    assert item.dedupe_id == "t1_comment"


def test_modmail_from_participant_uses_message_id_and_iso_time():
    item = normalize(modmail(), "modmail")
    assert item.kind == "modmail"
    assert item.modmail_from_participant is True
    assert item.dedupe_id == "modmail_abc_m1"
    assert item.author == "alice"
    assert item.created_utc > 0
    assert item.title == "Ban appeal"


def test_self_post_domain_is_not_a_link_domain():
    item = normalize(submission(is_self=True, domain="self.mysub"), "submission")
    assert item.is_self is True
    assert item.domain == ""


def test_listing_objects_are_not_fetched_for_missing_fields():
    class Submission:
        def __init__(self):
            self.name = "t3_lazy"
            self.title = "Hello"
            self.selftext = "text"
            self.author = "alice"
            self.subreddit = "mysub"
            self.domain = "cdn.example.com"
            self.permalink = "/r/mysub/comments/lazy/hello/"
            self.created_utc = 10
            self.is_self = False

        def __getattr__(self, name):
            raise AssertionError(f"fetched {name}")

    item = normalize(Submission(), "modqueue")
    assert item.kind == "submission"
    assert item.id == "t3_lazy"
    assert item.author == "alice"
    assert item.domain == "cdn.example.com"
    assert item.report_count == 0


def test_modmail_uses_the_newest_message_even_when_the_list_is_unsorted():
    from types import SimpleNamespace

    older = SimpleNamespace(
        id="m-old",
        body="we replied",
        date="2026-11-29T10:00:00+00:00",
        author=SimpleNamespace(name="modbot"),
    )
    newer = SimpleNamespace(
        id="m-new",
        body="please review",
        date="2026-11-29T12:00:00+00:00",
        author=SimpleNamespace(name="alice"),
    )
    item = normalize(modmail(messages=[older, newer]), "modmail")
    assert item.modmail_from_participant is True
    assert item.dedupe_id == "modmail_abc_m-new"
    assert item.body == "please review"


def test_modmail_from_a_moderator_is_not_incoming():
    message = type(modmail().messages[0])(
        id="m2",
        body="we replied",
        author=type(modmail().participant)(name="modbot"),
    )
    item = normalize(modmail(message=message), "modmail")
    assert item.modmail_from_participant is False
    assert item.dedupe_id == "modmail_abc_m2"
