"""Tests for the opt-in connector lanes: positions/patreon posts PUT to the Worker.

Real SQLite state (tmp_path) and a real Config; the collector, summarizer,
Telegram delivery and the publish HTTP call are the monkeypatched boundaries,
so nothing here reaches the network (AGENTS.md Hard rules).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import sqlite3
import urllib.error

import pytest

import digest.publish as publish_mod
from digest import deliver as deliver_mod
from digest import main as digest_main
from digest.collectors.patreon import PatreonCollectResult
from digest.config import Config, ConfigError
from digest.publish import publish_lane_post
from digest.state import (
    Item,
    clear_digest_connector_pending,
    commit_new_items,
    connect,
    create_digest,
    get_connector_pending_digests,
    get_pending_digests,
    init_db,
    mark_digest_connector_pending,
)

BASE_ENV = {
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
}
SITE = "https://news-site.example.workers.dev"
SUMMARY = "## Title\n\n**TL;DR:** Summary.\n\n- Point.\n"
PATREON_URL = "https://www.patreon.com/posts/x-1"


def _set_env(monkeypatch, tmp_path, **extra):
    for key, value in {
        **BASE_ENV,
        "STATE_DB_PATH": str(tmp_path / "state.db"),
        "PATREON_CAMPAIGN_ID": "7095842",
        "PATREON_SESSION_COOKIE": "cookie",
        "POSITIONS_TG_CHANNELS": "ASI_Alliance",
        "SITE_PUBLISH_URL": SITE,
        "SITE_INGEST_KEY": "ingest-secret",
        **extra,
    }.items():
        monkeypatch.setenv(key, value)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    _set_env(monkeypatch, tmp_path, CONNECTOR_LANES="positions,patreon")
    return Config.from_env()


@pytest.fixture
def cfg_off(tmp_path, monkeypatch):
    _set_env(monkeypatch, tmp_path)
    return Config.from_env()


# --- publish_lane_post ---


class _FakeResponse:
    def read(self) -> bytes:
        return b"{}"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _capture_urlopen(monkeypatch):
    captured: dict = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["headers"] = {k.lower(): v for k, v in request.headers.items()}
        captured["body"] = json.loads(request.data)
        return _FakeResponse()

    monkeypatch.setattr(publish_mod.urllib.request, "urlopen", fake_urlopen)
    return captured


def test_publish_lane_post_builds_the_request(monkeypatch):
    captured = _capture_urlopen(monkeypatch)

    publish_lane_post(
        7, "patreon", "body", "2026-08-22T08:00:00+00:00", 1, SITE, "k", source_url=PATREON_URL
    )

    assert captured["url"] == f"{SITE}/ingest/lane/7"
    assert captured["method"] == "PUT"
    assert captured["headers"]["x-ingest-key"] == "k"
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["headers"]["user-agent"] == "notification-digest/1.0"
    assert captured["body"] == {
        "lane": "patreon",
        "created_at": "2026-08-22T08:00:00+00:00",
        "item_count": 1,
        "body_md": "body",
        "source_url": PATREON_URL,
    }


def test_publish_lane_post_omits_a_missing_source_url(monkeypatch):
    captured = _capture_urlopen(monkeypatch)

    publish_lane_post(8, "positions", "b", "2026-08-22T08:00:00+00:00", 3, SITE, "k")

    assert "source_url" not in captured["body"]
    assert captured["body"]["lane"] == "positions"


def test_publish_lane_post_raises_on_http_error(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(publish_mod.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(urllib.error.HTTPError):
        publish_lane_post(1, "positions", "b", "2026-08-22T08:00:00+00:00", 1, SITE, "k")


# --- config ---


def test_connector_lanes_defaults_to_empty(cfg_off):
    assert cfg_off.connector_lanes == frozenset()


def test_connector_lanes_parses_both_with_whitespace_and_blanks(tmp_path, monkeypatch):
    _set_env(monkeypatch, tmp_path, CONNECTOR_LANES=" positions , patreon ,,")
    assert Config.from_env().connector_lanes == frozenset({"positions", "patreon"})


def test_connector_lanes_rejects_unknown_value(tmp_path, monkeypatch):
    _set_env(monkeypatch, tmp_path, CONNECTOR_LANES="positions,window")
    with pytest.raises(ConfigError, match="CONNECTOR_LANES"):
        Config.from_env()


def test_connector_lanes_requires_site_publish_url(tmp_path, monkeypatch):
    _set_env(monkeypatch, tmp_path, CONNECTOR_LANES="positions")
    monkeypatch.delenv("SITE_PUBLISH_URL")
    monkeypatch.delenv("SITE_INGEST_KEY")
    with pytest.raises(ConfigError, match="SITE_PUBLISH_URL"):
        Config.from_env()


# --- state ---


def _digest_with_item(conn, kind="positions", source_id="1"):
    item = Item(
        source="telegram",
        source_id=source_id,
        chat_id="-1001",
        chat_title="c",
        author="a",
        text="t",
        url=f"https://t.me/ASI_Alliance/{source_id}",
        fetched_at="2026-08-22T08:00:00+00:00",
    )
    commit_new_items(conn, [item], {})
    return create_digest(conn, SUMMARY, [item], kind=kind)


def test_migration_adds_the_column_to_an_old_schema_db(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "old.db"))
    init_db(conn)
    conn.execute("ALTER TABLE digests DROP COLUMN connector_pending")
    conn.execute("PRAGMA user_version = 8")
    conn.commit()

    init_db(conn)
    init_db(conn)  # idempotent

    columns = {r[1]: r for r in conn.execute("PRAGMA table_info(digests)").fetchall()}
    assert columns["connector_pending"][4] == "0"  # DEFAULT 0
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 10


def test_pending_functions_roundtrip(tmp_path):
    conn = connect(str(tmp_path / "s.db"))
    init_db(conn)
    first = _digest_with_item(conn, "positions", "1")
    second = _digest_with_item(conn, "positions", "2")
    other = _digest_with_item(conn, "patreon", "3")

    # Never pending by default.
    assert get_connector_pending_digests(conn, "positions") == []

    mark_digest_connector_pending(conn, second)
    mark_digest_connector_pending(conn, first)
    mark_digest_connector_pending(conn, other)

    rows = get_connector_pending_digests(conn, "positions")
    assert [r[0] for r in rows] == [first, second]
    assert rows[0][1] == SUMMARY and rows[0][3] == 1 and isinstance(rows[0][2], str)
    assert [r[0] for r in get_connector_pending_digests(conn, "patreon")] == [other]

    clear_digest_connector_pending(conn, first)
    assert [r[0] for r in get_connector_pending_digests(conn, "positions")] == [second]
    conn.close()


# --- lane runs ---


def _patreon_item(source_id: str) -> Item:
    return Item(
        source="patreon",
        source_id=source_id,
        chat_id=None,
        chat_title="Patreon",
        author=None,
        text=f"Cim {source_id}",
        url=PATREON_URL,
        embed_url=None,
        fetched_at="2026-08-21T16:00:00+00:00",
    )


def _tg_item(source_id: str) -> Item:
    return Item(
        source="telegram",
        source_id=source_id,
        chat_id="-1001",
        chat_title="ASI_Alliance",
        author="member",
        text=f"message {source_id}",
        url=f"https://t.me/ASI_Alliance/{source_id}",
        fetched_at="2026-08-22T08:00:00+00:00",
    )


@pytest.fixture
def wire(monkeypatch):
    """Stub the lanes' collection/summarize/Telegram edges and the lane PUT."""
    state: dict = {"puts": [], "telegram": [], "fail": False, "summary": SUMMARY}

    async def fake_collect(cfg, conn):
        return True

    monkeypatch.setattr(digest_main, "_collect_positions_chats", fake_collect)
    monkeypatch.setattr(digest_main, "summarize_positions", lambda *a, **k: state["summary"])
    monkeypatch.setattr(digest_main, "summarize_post", lambda *a, **k: SUMMARY)
    monkeypatch.setattr(
        digest_main.patreon_collector,
        "collect",
        lambda *a, **k: state.get("patreon_result", PatreonCollectResult(items=[])),
    )
    monkeypatch.setattr(
        digest_main,
        "deliver_channels",
        lambda conn, c, did, body, n, ts, done, st, **k: state["telegram"].append(did) or True,
    )

    def fake_put(digest_id, lane, body_md, created_at, item_count, url, key, **kwargs):
        state["puts"].append((digest_id, lane, kwargs.get("source_url"), url, key))
        if state["fail"]:
            raise urllib.error.URLError("secret-host-detail")

    monkeypatch.setattr(deliver_mod, "publish_lane_post", fake_put)
    return state


def _flags(cfg):
    conn = connect(cfg.state_db_path)
    rows = conn.execute(
        "SELECT kind, email_sent, site_published, connector_pending FROM digests ORDER BY id"
    ).fetchall()
    conn.close()
    return rows


def _seed_tg(cfg, *source_ids):
    conn = connect(cfg.state_db_path)
    init_db(conn)
    commit_new_items(conn, [_tg_item(s) for s in source_ids], {})
    conn.close()


class TestPositionsLane:
    def test_enabled_real_post_is_published_and_cleared(self, cfg, wire):
        _seed_tg(cfg, "1")

        assert digest_main.run_positions(cfg) is True

        assert [(p[1], p[3], p[4]) for p in wire["puts"]] == [("positions", SITE, "ingest-secret")]
        # Site/email pre-marking is unchanged; only connector_pending moved (set, then cleared).
        assert _flags(cfg) == [("positions", 1, 1, 0)]

    def test_disabled_marks_nothing_and_never_publishes(self, cfg_off, wire):
        _seed_tg(cfg_off, "1")

        assert digest_main.run_positions(cfg_off) is True

        assert wire["puts"] == []
        assert _flags(cfg_off) == [("positions", 1, 1, 0)]

    def test_publish_failure_keeps_the_flag_fails_the_run_but_telegram_went_out(
        self, cfg, wire, caplog
    ):
        _seed_tg(cfg, "1")
        wire["fail"] = True

        with caplog.at_level(logging.ERROR):
            assert digest_main.run_positions(cfg) is False

        assert len(wire["telegram"]) == 1
        assert _flags(cfg) == [("positions", 1, 1, 1)]
        assert "URLError" in caplog.text
        assert "secret-host-detail" not in caplog.text

    def test_a_later_quiet_run_retries_and_clears(self, cfg, wire):
        _seed_tg(cfg, "1")
        wire["fail"] = True
        digest_main.run_positions(cfg)
        wire["fail"] = False
        wire["puts"].clear()

        # Nothing new this run: it still retries the earlier failure.
        assert digest_main.run_positions(cfg) is True

        assert len(wire["puts"]) == 1
        assert _flags(cfg) == [("positions", 1, 1, 0)]

    def test_quiet_window_row_is_never_pending(self, cfg, wire):
        _seed_tg(cfg, "1")
        wire["summary"] = None

        assert digest_main.run_positions(cfg) is True

        assert wire["puts"] == []
        assert _flags(cfg) == [("positions-quiet", 1, 1, 0)]

    def test_connector_flag_does_not_change_get_pending_digests(self, cfg, wire):
        _seed_tg(cfg, "1")
        wire["fail"] = True
        digest_main.run_positions(cfg)

        conn = connect(cfg.state_db_path)
        # Telegram is stubbed (unsent); email/site stay resolved, so the pending
        # view is exactly what it was before connector lanes existed.
        assert [(p[0], p[2], p[3]) for p in get_pending_digests(conn, True, True, True)] == [
            (1, {"email": True, "site": True, "telegram": False}, "positions")
        ]
        conn.close()


class TestPatreonLane:
    def test_enabled_post_is_published_with_its_source_url(self, cfg, wire):
        wire["patreon_result"] = PatreonCollectResult(items=[_patreon_item("1")])

        assert digest_main.run_patreon(cfg) is True

        assert [(p[1], p[2]) for p in wire["puts"]] == [("patreon", PATREON_URL)]
        assert _flags(cfg) == [("patreon", 1, 1, 0)]

    def test_seed_row_is_never_pending(self, cfg, wire):
        wire["patreon_result"] = PatreonCollectResult(items=[], seeded=[_patreon_item("9")])

        assert digest_main.run_patreon(cfg) is True

        assert wire["puts"] == []
        assert _flags(cfg) == [("patreon", 1, 1, 0)]

    def test_disabled_marks_nothing_and_never_publishes(self, cfg_off, wire):
        wire["patreon_result"] = PatreonCollectResult(items=[_patreon_item("1")])

        assert digest_main.run_patreon(cfg_off) is True

        assert wire["puts"] == []
        assert _flags(cfg_off) == [("patreon", 1, 1, 0)]

    def test_failure_then_quiet_retry(self, cfg, wire):
        wire["patreon_result"] = PatreonCollectResult(items=[_patreon_item("1")])
        wire["fail"] = True
        assert digest_main.run_patreon(cfg) is False
        assert len(wire["telegram"]) == 1
        assert _flags(cfg) == [("patreon", 1, 1, 1)]

        wire["fail"] = False
        wire["patreon_result"] = PatreonCollectResult(items=[])
        assert digest_main.run_patreon(cfg) is True
        assert _flags(cfg) == [("patreon", 1, 1, 0)]
        assert wire["puts"][-1][2] == PATREON_URL

    def test_a_failed_collect_still_retries_the_publish(self, cfg, wire):
        wire["patreon_result"] = PatreonCollectResult(items=[_patreon_item("1")])
        wire["fail"] = True
        digest_main.run_patreon(cfg)
        wire["fail"] = False
        wire["patreon_result"] = PatreonCollectResult(failed=True)

        assert digest_main.run_patreon(cfg) is False  # collector failure stays a failure
        assert _flags(cfg) == [("patreon", 1, 1, 0)]


def test_publish_pass_for_a_lane_outside_the_set_is_a_cheap_success(cfg_off, wire):
    conn = sqlite3.connect(":memory:")
    assert deliver_mod.publish_connector_pending(conn, dataclasses.replace(cfg_off), "patreon")
    assert wire["puts"] == []
