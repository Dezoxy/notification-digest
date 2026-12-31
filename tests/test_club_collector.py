from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import partial
from unittest.mock import Mock, call

import pytest

from digest.collectors.club import FEED_URL, ORIGIN, SCOPE, ClubUnavailable
from digest.collectors.club import collect as collect_club

NEWEST = f"{ORIGIN}/c/piaci-hirek/legujabb"
NEWER = f"{ORIGIN}/c/piaci-hirek/uj"
CHECKPOINT = f"{ORIGIN}/c/piaci-hirek/hatar"
OLDER = f"{ORIGIN}/c/piaci-hirek/regebbi"
EMAIL = "club+member@example.test"
PASSWORD = "  fixture password  "
collect = partial(collect_club, email=EMAIL, password=PASSWORD)


@pytest.fixture
def reader(monkeypatch):
    from digest import club_browser

    reader = Mock()
    reader.links.return_value = [NEWEST, NEWER, CHECKPOINT, OLDER]
    reader.article.return_value = ("  Heti hír ", " A bejegyzés szövege. ")

    @contextmanager
    def open_club(email, password):
        assert (email, password) == (EMAIL, PASSWORD)
        yield reader

    monkeypatch.setattr(club_browser, "open_club", open_club)
    return reader


def test_collects_only_newer_articles_and_normalizes_items(reader):
    reader.links.return_value = [
        FEED_URL,
        f"{ORIGIN}/c/piaci-hirek",
        "https://simulator.example/c/piaci-hirek/uj",
        f"{ORIGIN}.example/c/piaci-hirek/uj",
        NEWEST,
        NEWEST,
        NEWER,
        CHECKPOINT,
        OLDER,
    ]
    lookup = Mock(return_value=set())

    result = collect(CHECKPOINT, lookup)

    assert not result.failed
    assert reader.article.call_args_list == [call(NEWEST), call(NEWER)]
    lookup.assert_called_once_with(["club:/c/piaci-hirek/legujabb", "club:/c/piaci-hirek/uj"])
    assert [item.url for item in result.items] == [NEWEST, NEWER]
    newest = result.items[0]
    assert newest.source == "patreon"
    assert newest.source_id == "club:/c/piaci-hirek/legujabb"
    assert newest.chat_title == "KriptoVadász Klub"
    assert newest.text == "Heti hír\n\nA bejegyzés szövege."
    assert newest.embed_url is None
    assert datetime.fromisoformat(newest.fetched_at).utcoffset() == timedelta(0)
    assert result.cursor_updates == {("patreon", SCOPE): NEWEST}


def test_retry_skips_known_ids_and_still_proposes_newest_cursor(reader):
    result = collect(CHECKPOINT, lambda ids: {ids[0]})

    assert not result.failed
    reader.article.assert_called_once_with(NEWER)
    assert [item.url for item in result.items] == [NEWER]
    assert result.cursor_updates == {("patreon", SCOPE): NEWEST}


def test_empty_new_window_is_a_success_when_checkpoint_is_present(reader):
    lookup = Mock()

    result = collect(NEWEST, lookup)

    assert not result.failed
    assert not result.items
    assert result.cursor_updates == {("patreon", SCOPE): NEWEST}
    lookup.assert_not_called()
    reader.article.assert_not_called()


@pytest.mark.parametrize("links", [[], [FEED_URL], [NEWEST, OLDER]])
def test_missing_checkpoint_fails_without_reading_any_articles(reader, links):
    reader.links.return_value = links

    result = collect(CHECKPOINT, Mock())

    assert result.failed
    assert not result.items
    assert not result.cursor_updates
    reader.article.assert_not_called()


def test_invalid_checkpoint_never_reads_feed(reader):
    result = collect(f"{CHECKPOINT}#fragment", Mock())

    assert result.failed
    assert not result.cursor_updates
    reader.links.assert_not_called()


@pytest.mark.parametrize("slug", ["%2e%2e", "uj?preview=true", "uj/extra", "uj#fragment"])
def test_noncanonical_on_host_article_blocks_cursor_advancement(reader, slug):
    reader.links.return_value = [NEWEST, f"{ORIGIN}/c/piaci-hirek/{slug}", CHECKPOINT]

    result = collect(CHECKPOINT, Mock())

    assert result.failed
    assert not result.cursor_updates
    reader.article.assert_not_called()


@pytest.mark.parametrize("invalid", [(" ", "body"), ("title", " "), ClubUnavailable("private")])
def test_article_failure_discards_partial_batch_and_cursor(reader, caplog, invalid):
    reader.article.side_effect = [("title", "body"), invalid]

    result = collect(CHECKPOINT, lambda ids: set())

    assert result.failed
    assert not result.items
    assert not result.cursor_updates
    assert "private" not in caplog.text


def test_feed_auth_failure_is_not_reported_as_quiet(reader, caplog):
    reader.links.side_effect = ClubUnavailable("private")

    result = collect(CHECKPOINT, Mock())

    assert result.failed
    assert not result.cursor_updates
    assert "private" not in caplog.text


def test_login_failure_is_redacted_and_does_not_propose_cursor(monkeypatch, caplog):
    from digest import club_browser

    failed_login = Mock(side_effect=ClubUnavailable(f"{EMAIL} {PASSWORD}"))
    monkeypatch.setattr(club_browser, "open_club", failed_login)

    result = collect(CHECKPOINT, Mock())

    failed_login.assert_called_once_with(EMAIL, PASSWORD)
    assert result.failed
    assert not result.cursor_updates
    assert EMAIL not in caplog.text
    assert PASSWORD.strip() not in caplog.text


def test_large_article_is_truncated_to_prompt_budget(reader):
    reader.article.return_value = ("Title", "x" * 50_000)

    result = collect(NEWER, lambda ids: set())

    assert not result.failed
    assert len(result.items[0].text) == 48_000
    assert result.items[0].text.startswith("Title\n\n")
