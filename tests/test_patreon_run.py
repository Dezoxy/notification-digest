"""Tests for run_patreon: orchestration, seeding, and per-post isolation.

Drives a real SQLite state database (tmp_path) so the dedup and seeding
invariants are exercised against the actual schema rather than a mock. The
collector's HTTP edge and the Claude CLI are the two external boundaries,
and both are monkeypatched -- per AGENTS.md, tests never reach the network.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from digest import main as digest_main
from digest.collectors.base import CollectResult
from digest.collectors.patreon import PatreonCollectResult
from digest.config import Config
from digest.state import (
    Item,
    connect,
    get_cursors,
    get_digest_post_link,
    get_unsummarized_items,
    init_db,
    known_source_ids,
)


def make_item(source_id: str, embed_url: str | None = None) -> Item:
    return Item(
        source="patreon",
        source_id=source_id,
        chat_id=None,
        chat_title="Patreon",
        author=None,
        text=f"Cím {source_id}\n\nTörzsszöveg {source_id}",
        url=f"https://www.patreon.com/kriptovadasz/posts/x-{source_id}",
        embed_url=embed_url,
        fetched_at="2026-08-21T16:00:00+00:00",
    )


SUMMARY = "## Cím\n\n**TL;DR:** Összefoglaló.\n\n- Pont egy.\n"


def _recent_created_at(hours_ago: float = 1) -> str:
    """An ISO8601 UTC created_at `hours_ago` in the past, relative to the real wall clock.

    Never a fixed literal for a digest a test expects to be DELIVERED:
    digest/deliver.py's `_deliver_telegram` GUARD 1 (`_TELEGRAM_MAX_AGE`,
    24h) compares `created_at` against `datetime.now(UTC)` at call time, so
    a literal silently ages out of the window and the test starts failing
    for a reason unrelated to what it covers -- which is exactly what
    happened here: a literal `2026-08-21T16:00:00+00:00` passed on the day
    it was written and began failing 24 hours later, because the guard
    returned True before the partial-send branch under test was ever
    reached. Mirrors tests/test_main.py's helper of the same name.
    """
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """A REAL Config, not a hand-rolled stand-in.

    A stub class was used here first and it hid a live AttributeError: the
    stub declared `claude_model`, run_patreon read `cfg.claude_model`, and
    both were wrong -- the real field is `codex_model`. The fake agreed
    with the bug, so 1085 tests passed and the first real run crashed. A
    dataclass built from env cannot drift from the code that reads it.
    """
    for key, value in {
        "TG_API_ID": "12345",
        "TG_API_HASH": "hash",
        "TG_SESSION": "session",
        "TG_CHAT_ALLOWLIST": "123",
        "SMTP_HOST": "smtp.example.com",
        "SMTP_PORT": "587",
        "SMTP_USER": "user@example.com",
        "SMTP_PASSWORD": "pw",
        "DIGEST_FROM": "d@example.com",
        "DIGEST_TO": "me@example.com",
        "STATE_DB_PATH": str(tmp_path / "state.db"),
        "PATREON_CAMPAIGN_ID": "7095842",
        "PATREON_SESSION_COOKIE": "cookie",
        "TELEGRAM_PATREON_THREAD_ID": "317",
    }.items():
        monkeypatch.setenv(key, value)
    return Config.from_env()


@pytest.fixture
def wire(monkeypatch):
    """Patch the collector and the summarizer; capture what would be delivered."""

    def _wire(result, summarize=None, deliver=None):
        monkeypatch.setattr(digest_main.patreon_collector, "collect", lambda *a, **k: result)
        monkeypatch.setattr(digest_main, "summarize_post", summarize or (lambda *a, **k: SUMMARY))
        sent = []
        monkeypatch.setattr(
            digest_main,
            "deliver_channels",
            deliver or (lambda conn, c, did, body, n, ts, done, st, **k: sent.append(did) or True),
        )
        return sent

    return _wire


@pytest.fixture
def club_cfg(cfg):
    return replace(
        cfg,
        patreon_campaign_id="",
        patreon_session_cookie="",
        club_after_url="https://klub.kriptovadasz.hu/c/bitcoin/cutover",
        club_login_email="club+member@example.test",
        club_login_password="  fixture password  ",
    )


def test_cloud_club_reads_article_and_checkpoints_before_ack(club_cfg, wire, monkeypatch, tmp_path):
    import time
    from contextlib import nullcontext
    from unittest.mock import Mock

    from digest import cloud_run, club_browser, club_trigger
    from digest.config import CloudConfig

    cfg = replace(
        club_cfg, club_trigger_url="https://marker.example.test", club_trigger_token="x" * 40
    )
    cloud = CloudConfig("https://example.test", "digest", data_dir=str(tmp_path))
    newest = "https://klub.kriptovadasz.hu/c/bitcoin/newest"
    reader = Mock()
    reader.links.return_value = [newest, cfg.club_after_url]
    reader.article.return_value = ("Title", "Full text")
    open_club = Mock(return_value=nullcontext(reader))
    monkeypatch.setattr(club_browser, "open_club", open_club)
    state = Mock(lease_deadline=time.monotonic() + 60)
    persisted = []
    state.checkpoint.side_effect = lambda conn: persisted.append(get_cursors(conn, "patreon"))
    sent = wire(PatreonCollectResult(failed=True))

    def acknowledge(origin, token, generation):
        assert (origin, token, generation) == (cfg.club_trigger_url, cfg.club_trigger_token, 9)
        assert persisted[-1] == {"club": newest}
        assert len(sent) == 1

    ack = Mock(side_effect=acknowledge)
    monkeypatch.setattr(club_trigger, "acknowledge_generation", ack)
    assert cloud_run.run_job(
        "patreon", cloud, cfg, "2026-07-05T05:50:00+00:00", state, club_generation=9
    )
    open_club.assert_called_once_with(cfg.club_login_email, cfg.club_login_password)
    reader.article.assert_called_once_with(newest)
    ack.assert_called_once()


def test_club_retry_preserves_checkpoint_and_skips_summarized_posts(club_cfg, wire, monkeypatch):
    newest = "https://klub.kriptovadasz.hu/c/bitcoin/newest"
    older = "https://klub.kriptovadasz.hu/c/bitcoin/older"
    articles = [
        replace(make_item("club:newest"), url=newest),
        replace(make_item("club:older"), url=older),
    ]
    failed = True
    checkpoints = []

    def summarize(item, *args, **kwargs):
        if failed and item == articles[1]:
            raise digest_main.SummarizeError("temporary failure")
        return SUMMARY

    def collect(after_url, known_ids, *, email, password):
        assert (email, password) == (club_cfg.club_login_email, club_cfg.club_login_password)
        checkpoints.append(after_url)
        known = known_ids([item.source_id for item in articles])
        return CollectResult(
            items=[item for item in articles if item.source_id not in known],
            cursor_updates={("patreon", digest_main.club_collector.SCOPE): newest},
        )

    sent = wire(PatreonCollectResult(failed=True), summarize=summarize)
    monkeypatch.setattr(digest_main.club_collector, "collect", collect)

    assert digest_main.run_patreon(club_cfg) is False
    conn = connect(club_cfg.state_db_path)
    try:
        assert get_cursors(conn, "patreon") == {}
        assert len(sent) == 1

        failed = False
        assert digest_main.run_patreon(club_cfg) is True
        assert get_cursors(conn, "patreon") == {digest_main.club_collector.SCOPE: newest}
        assert len(sent) == 2

        def no_writes(*args, **kwargs):
            pytest.fail("quiet poll rewrote an unchanged checkpoint")

        monkeypatch.setattr(digest_main, "commit_new_items", no_writes)
        assert digest_main.run_patreon(club_cfg) is True
        assert len(sent) == 2
        assert checkpoints == [club_cfg.club_after_url, club_cfg.club_after_url, newest]
    finally:
        conn.close()


@pytest.mark.parametrize("outcome", ["fetch_failure", "delivery_failure", "quiet"])
def test_club_cursor_advances_only_on_success(club_cfg, wire, monkeypatch, outcome):
    newest = "https://klub.kriptovadasz.hu/c/bitcoin/newest"
    items = [replace(make_item("club:newest"), url=newest)] if outcome == "delivery_failure" else []
    result = CollectResult(
        items=items,
        failed=outcome == "fetch_failure",
        cursor_updates={("patreon", digest_main.club_collector.SCOPE): newest},
    )
    wire(PatreonCollectResult(failed=True), deliver=lambda *a, **k: False)
    monkeypatch.setattr(digest_main.club_collector, "collect", lambda *a, **k: result)

    assert digest_main.run_patreon(club_cfg) is (outcome == "quiet")
    conn = connect(club_cfg.state_db_path)
    try:
        expected = {digest_main.club_collector.SCOPE: newest} if outcome == "quiet" else {}
        assert get_cursors(conn, "patreon") == expected
    finally:
        conn.close()


class TestDisabledAndFailure:
    def test_unconfigured_collector_is_success_not_failure(self, tmp_path, monkeypatch):
        # A timer firing against a deliberately unconfigured collector must
        # not alert.
        for key, value in {
            "TG_API_ID": "12345",
            "TG_API_HASH": "h",
            "TG_SESSION": "s",
            "TG_CHAT_ALLOWLIST": "1",
            "SMTP_HOST": "s",
            "SMTP_PORT": "587",
            "SMTP_USER": "u@e.com",
            "SMTP_PASSWORD": "p",
            "DIGEST_FROM": "d@e.com",
            "DIGEST_TO": "m@e.com",
            "STATE_DB_PATH": str(tmp_path / "s.db"),
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.delenv("PATREON_CAMPAIGN_ID", raising=False)
        monkeypatch.delenv("PATREON_SESSION_COOKIE", raising=False)
        assert digest_main.run_patreon(Config.from_env()) is True

    def test_collector_failure_fails_the_run(self, cfg, wire):
        wire(PatreonCollectResult(failed=True))
        assert digest_main.run_patreon(cfg) is False

    def test_no_new_posts_is_success(self, cfg, wire):
        wire(PatreonCollectResult(items=[]))
        assert digest_main.run_patreon(cfg) is True


class TestSeeding:
    def test_seeded_posts_are_recorded_but_never_delivered(self, cfg, wire):
        seeded = [make_item(str(i)) for i in range(5, 20)]
        sent = wire(PatreonCollectResult(items=[make_item("1")], seeded=seeded))

        assert digest_main.run_patreon(cfg) is True

        conn = connect(cfg.state_db_path)
        # Every seeded post counts as known, so the next run skips them...
        known = known_source_ids(conn, "patreon", [i.source_id for i in seeded])
        assert known == {i.source_id for i in seeded}
        # ...and exactly one digest was delivered: the real post, not them.
        assert len(sent) == 1
        conn.close()

    def test_the_seed_digest_is_marked_sent_on_every_channel(self, cfg, wire):
        wire(PatreonCollectResult(items=[], seeded=[make_item("9")]))
        digest_main.run_patreon(cfg)

        conn = connect(cfg.state_db_path)
        row = conn.execute(
            "SELECT email_sent, site_published, telegram_sent, kind FROM digests"
        ).fetchone()
        # get_pending_digests must never pick this up -- nothing may fire.
        assert row[0] == 1 and row[1] == 1 and row[2] == 1
        assert row[3] == "patreon"
        conn.close()

    def test_seeded_items_never_reach_the_window_digest(self, cfg, wire):
        # The bug this guards: a bare `WHERE digest_id IS NULL` sweep would
        # have delivered every Patreon post a second time inside the
        # 06:00/12:00 briefing, in a different topic.
        wire(PatreonCollectResult(items=[make_item("1")], seeded=[make_item("9")]))
        digest_main.run_patreon(cfg)

        conn = connect(cfg.state_db_path)
        assert get_unsummarized_items(conn) == []
        conn.close()


class TestPerPostIsolation:
    def test_each_post_gets_its_own_digest(self, cfg, wire):
        sent = wire(PatreonCollectResult(items=[make_item(str(i)) for i in range(3)]))
        assert digest_main.run_patreon(cfg) is True
        assert len(sent) == 3

    def test_club_article_and_patreon_post_keep_distinct_ids_and_links(self, cfg, wire):
        patreon = make_item("123")
        club = Item(
            source="patreon",
            source_id="club:123",
            chat_id=None,
            chat_title="KriptoVadász Klub",
            author=None,
            text="Synthetic club article",
            url="https://klub.kriptovadasz.hu/c/bitcoin/test-article",
            fetched_at=patreon.fetched_at,
        )
        sent = wire(PatreonCollectResult(items=[club, patreon]))

        assert digest_main.run_patreon(cfg) is True
        assert len(set(sent)) == 2

        conn = connect(cfg.state_db_path)
        try:
            assert known_source_ids(conn, "patreon", ["123", "club:123"]) == {"123", "club:123"}
            rows = conn.execute("SELECT source_id, digest_id FROM items").fetchall()
            assert dict(rows) == {"123": sent[0], "club:123": sent[1]}
            assert [get_digest_post_link(conn, digest_id) for digest_id in sent] == [
                (patreon.url, None),
                (club.url, None),
            ]
        finally:
            conn.close()

    def test_posts_are_delivered_oldest_first(self, cfg, wire, monkeypatch):
        # The collector returns newest-first; a burst should still read in
        # the order the author wrote it.
        seen = []
        monkeypatch.setattr(
            digest_main.patreon_collector,
            "collect",
            lambda *a, **k: PatreonCollectResult(items=[make_item("3"), make_item("2")]),
        )
        monkeypatch.setattr(
            digest_main,
            "summarize_post",
            lambda item, *a, **k: seen.append(item.source_id) or SUMMARY,
        )
        monkeypatch.setattr(digest_main, "deliver_channels", lambda *a, **k: True)
        digest_main.run_patreon(cfg)
        assert seen == ["2", "3"]

    def test_one_failing_post_does_not_stop_the_others(self, cfg, wire):
        from digest.summarize import SummarizeError

        def flaky(item, *a, **k):
            if item.source_id == "2":
                raise SummarizeError("model refused")
            return SUMMARY

        sent = wire(
            PatreonCollectResult(items=[make_item("1"), make_item("2"), make_item("3")]),
            summarize=flaky,
        )
        # Run reports failure so the OnFailure alert fires...
        assert digest_main.run_patreon(cfg) is False
        # ...but the two healthy posts still went out.
        assert len(sent) == 2

    def test_a_failed_post_is_retried_next_run(self, cfg, wire):
        from digest.summarize import SummarizeError

        def always_fails(item, *a, **k):
            raise SummarizeError("model refused")

        wire(PatreonCollectResult(items=[make_item("1")]), summarize=always_fails)
        digest_main.run_patreon(cfg)

        conn = connect(cfg.state_db_path)
        init_db(conn)
        # No digest row was created, so the item keeps digest_id NULL and
        # known_source_ids still reports it unknown -- self-healing.
        assert known_source_ids(conn, "patreon", ["1"]) == set()
        conn.close()


class TestChannelSuppression:
    def test_email_and_site_are_always_hidden(self, cfg, monkeypatch):
        # These summaries are of PAYWALLED posts. The site channel is a
        # public news site; publishing there would redistribute purchased
        # content. This must not be one env var away from happening.
        captured = {}
        monkeypatch.setattr(
            digest_main.patreon_collector,
            "collect",
            lambda *a, **k: PatreonCollectResult(items=[make_item("1")]),
        )
        monkeypatch.setattr(digest_main, "summarize_post", lambda *a, **k: SUMMARY)
        monkeypatch.setattr(
            digest_main,
            "deliver_channels",
            lambda *a, **k: captured.update(k) or True,
        )
        digest_main.run_patreon(cfg)

        assert captured["hidden"] == frozenset({"email", "site"})
        assert captured["kind"] == "patreon"

    def test_suppression_survives_email_being_enabled_later(self, cfg, wire):
        # deliver_channels only marks a HIDDEN channel's flag when that
        # channel is enabled, and email is disabled on the real VM. Left at
        # 0, every Patreon digest would become pending the moment
        # EMAIL_ENABLED was flipped on -- mailing out summaries of paywalled
        # posts in one burst. The flags must be written regardless.
        wire(PatreonCollectResult(items=[make_item("1")]))
        digest_main.run_patreon(cfg)

        conn = connect(cfg.state_db_path)
        rows = conn.execute(
            "SELECT email_sent, site_published FROM digests WHERE kind = 'patreon'"
        ).fetchall()
        assert rows and all(email == 1 and site == 1 for email, site in rows)
        conn.close()


class TestPartialSendBreaker:
    def test_a_mid_chain_429_trips_the_run_breaker(self, cfg, monkeypatch):
        # deliver.py's partial handler must set telegram_state.rate_limited,
        # mirroring the whole-message 429 branch -- so the posts AFTER the
        # partially-sent one are skipped this run instead of piling into a
        # rate-limited API.
        from digest.deliver import TelegramRunState, _deliver_telegram
        from digest.publish import TelegramPartialSend
        from digest.state import connect, init_db

        conn = connect(cfg.state_db_path)
        init_db(conn)

        def boom(conn_, digest_id):
            return ("https://www.patreon.com/x", None)

        monkeypatch.setattr("digest.deliver.get_digest_post_link", boom)

        def partial(*a, **k):
            raise TelegramPartialSend(1, 2, status=429)

        monkeypatch.setattr("digest.deliver.send_telegram_post", partial)
        monkeypatch.setattr("digest.deliver.mark_digest_telegram_sent", lambda c, d: None)

        state = TelegramRunState()
        ok = _deliver_telegram(conn, cfg, 1, "## x", _recent_created_at(), state, kind="patreon")

        assert ok is False
        assert state.rate_limited is True
        conn.close()
