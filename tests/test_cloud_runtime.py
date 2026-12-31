"""Offline failure injection for cloud execution and publication boundaries."""

import json
import sqlite3
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from digest import cloud_context, deliver
from digest.cloud_context import CloudHooks, CloudSafetyError, cloud_execution
from digest.cloud_run import LeaseWatchdog, _dispatch, run_job, scheduled_slot
from digest.config import CloudConfig, Config, ConfigError
from digest.publish import TelegramSendError
from digest.state import (
    Item,
    cloud_slot_completed,
    commit_new_items,
    complete_cloud_slot,
    connect,
    create_digest,
    get_cursors,
    get_delivery_intent,
    init_db,
    reconcile_delivery,
    set_delivery_intent,
)


@pytest.fixture
def conn():
    database = connect(":memory:")
    init_db(database)
    yield database
    database.close()


def _config() -> Config:
    return Config(
        tg_api_id=1,
        tg_api_hash="mock",
        tg_session="mock",
        tg_chat_allowlist=(1,),
        smtp_host="mock",
        smtp_port=587,
        smtp_user="mock",
        smtp_password="mock",
        digest_from="mock@example.com",
        digest_to="mock@example.com",
        telegram_notify_bot_token="mock",
        telegram_notify_chat_id=-1,
    )


def _send(conn, digest_id):
    return deliver._deliver_telegram(
        conn,
        _config(),
        digest_id,
        "body",
        datetime.now(UTC).isoformat(),
        deliver.TelegramRunState(),
    )


@pytest.mark.parametrize(
    "job,stamp,expected",
    [
        ("daily", "2026-07-05T18:35:00+00:00", "2026-07-05T18:30:00+00:00"),
        ("daily", "2026-01-04T19:40:00+00:00", "2026-01-04T19:30:00+00:00"),
        ("daily", "2026-01-04T18:30:00+00:00", None),
        ("daily", "2026-07-05T19:30:00+00:00", None),
        ("weekly", "2026-07-05T19:50:00+00:00", "2026-07-05T19:45:00+00:00"),
        ("weekly", "2026-01-04T20:55:00+00:00", "2026-01-04T20:45:00+00:00"),
        ("weekly", "2026-07-06T19:45:00+00:00", None),
        ("patreon", "2026-07-06T01:00:00+00:00", "2026-07-06T00:50:00+00:00"),
        ("overnight", "2026-07-06T00:05:00+00:00", "2026-07-06T00:00:00+00:00"),
    ],
)
def test_slot_timezone_and_delayed_start(job, stamp, expected):
    assert scheduled_slot(job, datetime.fromisoformat(stamp)) == expected


def test_late_due_slot_is_failure_and_explicit_catchup_remains_possible():
    now = datetime(2026, 7, 5, 18, 41, tzinfo=UTC)
    with pytest.raises(ValueError, match="grace"):
        scheduled_slot("daily", now)
    slot = datetime(2026, 7, 5, 18, 30, tzinfo=UTC)
    assert scheduled_slot("daily", now, catch_up_slot=slot) == slot.isoformat()


@pytest.mark.parametrize(
    "job,slot",
    [
        ("daily", datetime(2026, 1, 4, 18, 30, tzinfo=UTC)),
        ("relay", datetime(2026, 1, 4, 18, 41, tzinfo=UTC)),
        ("weekly", datetime(2026, 1, 5, 20, 45, tzinfo=UTC)),
    ],
)
def test_manual_catchup_cannot_bypass_schedule_validation(job, slot):
    with pytest.raises(ValueError, match="schedule"):
        scheduled_slot(job, slot + timedelta(days=1), catch_up_slot=slot)


def test_unknown_job_rejected():
    with pytest.raises(ValueError):
        scheduled_slot("typo", datetime.now(UTC))


def test_committed_cursor_is_checkpointed_before_continuing(conn):
    snapshots = []
    with cloud_execution(
        CloudHooks(lambda: None, lambda db: snapshots.append(get_cursors(db, "x")))
    ):
        commit_new_items(conn, [], {("x", "notifications"): "12"})
    assert snapshots[-1] == {"notifications": "12"}


def test_missing_lease_blocks_commit_and_cannot_be_caught_as_soft_failure(conn):
    def lost():
        raise RuntimeError("lease lost")

    with cloud_execution(CloudHooks(lost, Mock())):
        with pytest.raises(CloudSafetyError):
            complete_cloud_slot(conn, "relay", "slot")
    conn.rollback()
    assert not cloud_slot_completed(conn, "relay", "slot")


def test_pre_send_checkpoint_failure_prevents_api_call(conn, monkeypatch):
    digest_id = create_digest(conn, "body", [])
    send = Mock()
    monkeypatch.setattr(deliver, "send_telegram_tldr", send)

    def unavailable(_):
        raise RuntimeError("storage unavailable")

    with cloud_execution(CloudHooks(lambda: None, unavailable)):
        with pytest.raises(CloudSafetyError):
            _send(conn, digest_id)
    send.assert_not_called()


def test_acknowledged_send_with_failed_checkpoint_never_blindly_resends(conn, monkeypatch):
    digest_id = create_digest(conn, "body", [])
    durable = sqlite3.connect(":memory:")
    sent = []
    monkeypatch.setattr(deliver, "send_telegram_tldr", lambda *args: sent.append(args))

    def snapshot(db):
        if sent:
            raise RuntimeError("ack checkpoint unavailable")
        db.backup(durable)

    with cloud_execution(CloudHooks(lambda: None, snapshot)):
        with pytest.raises(CloudSafetyError):
            _send(conn, digest_id)
    # The restored generation contains inflight, never the unpersisted flag.
    assert get_delivery_intent(durable, digest_id, "telegram") == "inflight"
    send = Mock()
    monkeypatch.setattr(deliver, "send_telegram_tldr", send)
    with cloud_execution(CloudHooks(lambda: None, lambda _: None)):
        assert _send(durable, digest_id) is False
    send.assert_not_called()
    assert get_delivery_intent(durable, digest_id, "telegram") == "uncertain"
    durable.close()


@pytest.mark.parametrize(
    "status,outcome", [(400, "pending"), (429, "pending"), (500, "uncertain"), (None, "uncertain")]
)
def test_rejected_send_is_retryable_but_ambiguous_send_requires_reconciliation(
    conn, monkeypatch, status, outcome
):
    digest_id = create_digest(conn, "body", [])
    monkeypatch.setattr(
        deliver,
        "send_telegram_tldr",
        Mock(
            side_effect=TelegramSendError(
                "mock",
                status=status,
            )
        ),
    )
    with cloud_execution(CloudHooks(lambda: None, lambda _: None)):
        assert _send(conn, digest_id) is False
    assert get_delivery_intent(conn, digest_id, "telegram") == outcome


def test_manual_reconciliation_atomically_confirms_flag_and_intent(conn):
    digest_id = create_digest(conn, "body", [])
    set_delivery_intent(conn, digest_id, "telegram", "uncertain")
    snapshots = []

    def snapshot(db):
        snapshots.append(
            (
                get_delivery_intent(db, digest_id, "telegram"),
                db.execute(
                    "SELECT telegram_sent FROM digests WHERE id=?",
                    (digest_id,),
                ).fetchone()[0],
            )
        )

    with cloud_execution(CloudHooks(lambda: None, snapshot)):
        reconcile_delivery(conn, digest_id, "telegram", "confirmed")
    assert snapshots == [("confirmed", 1)]


def test_watchdog_fences_before_expiry_even_if_renewal_thread_is_blocked():
    state = Mock(lease_deadline=60)
    fence = Mock()
    watcher = LeaseWatchdog(state, fence, clock=lambda: 50)
    watcher.stopped.wait = Mock(return_value=False)
    # Arrange one iteration then stop, without real sleep or signals.
    fence.side_effect = lambda: watcher.stopped.wait.configure_mock(return_value=True)
    watcher._watch()
    fence.assert_called_once()
    with pytest.raises(RuntimeError):
        watcher.guard()


def test_context_defaults_to_local_after_failure():
    with pytest.raises(CloudSafetyError):
        with cloud_execution(CloudHooks(Mock(side_effect=RuntimeError()), Mock())):
            cloud_context.guard()
    assert not cloud_context.active()


def test_failure_reporting_is_scoped_to_cloud_execution():
    outer, inner = [], []
    cloud_context.report_failure("collection")
    with cloud_execution(CloudHooks(lambda: None, Mock(), outer.append)):
        cloud_context.report_failure("collection")
        with cloud_execution(CloudHooks(lambda: None, Mock(), inner.append)):
            cloud_context.report_failure("summarization")
        cloud_context.report_failure("delivery")
    cloud_context.report_failure("delivery")
    assert outer == ["collection", "delivery"]
    assert inner == ["summarization"]


def test_cloud_config_rejects_endpoint_injection_without_echoing_value(monkeypatch):
    monkeypatch.setenv("DIGEST_CLOUD_ACCOUNT_URL", "https://attacker.example/token")
    with pytest.raises(ConfigError, match="DIGEST_CLOUD_ACCOUNT_URL") as error:
        CloudConfig.from_env()
    assert "attacker" not in str(error.value)


def test_cloud_config_accepts_normalized_azure_primary_endpoint(monkeypatch):
    monkeypatch.setenv("DIGEST_CLOUD_ACCOUNT_URL", "https://digeststore.blob.core.windows.net/")
    monkeypatch.setenv("DIGEST_CLOUD_CONTAINER", "digest-state")
    assert CloudConfig.from_env().account_url == "https://digeststore.blob.core.windows.net"


def test_job_resume_skips_completed_slot_and_backup_prunes(tmp_path, monkeypatch):
    db = connect(str(tmp_path / "state.db"))
    init_db(db)
    db.close()
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    state = Mock(lease_deadline=time.monotonic() + 60)
    dispatch = Mock(return_value=True)
    monkeypatch.setattr("digest.cloud_run._dispatch", dispatch)
    assert run_job("relay", cloud, _config(), "2026-07-05T19:40:00+00:00", state)
    assert run_job("relay", cloud, _config(), "2026-07-05T19:40:00+00:00", state)
    dispatch.assert_called_once()
    assert state.release.call_count == 2
    order = Mock()
    copy = order.copy
    state.prune = order.prune
    monkeypatch.setattr("digest.cloud_backup.copy_daily_backup", copy)
    assert run_job("backup", cloud, _config(), "2026-07-05T04:15:00+00:00", state)
    copy.assert_called_once_with(state, cloud)
    state.prune.assert_called_once()
    # The independent copy must not depend on prune succeeding.
    assert [call[0] for call in order.mock_calls] == ["copy", "prune"]
    assert any(call.kwargs.get("daily_backup") for call in state.checkpoint.call_args_list)


def _login_cloud(tmp_path) -> CloudConfig:
    return CloudConfig(
        "https://digeststore.blob.core.windows.net",
        "digest",
        data_dir=str(tmp_path),
        codex_auth_secret_url="https://digest-vault.vault.azure.net/secrets/digest-codex-auth",
        codex_home=str(tmp_path / "codex"),
    )


def _seed_state_db(tmp_path) -> None:
    db = connect(str(tmp_path / "state.db"))
    init_db(db)
    db.close()


def test_model_job_restores_the_login_under_the_lease_and_stores_it_before_release(
    tmp_path, monkeypatch, caplog
):
    _seed_state_db(tmp_path)
    order = Mock()
    state = Mock(lease_deadline=time.monotonic() + 60)
    state.acquire, state.restore, state.release = order.acquire, order.state, order.release
    login = Mock()
    login.restore, login.store = order.login_restore, order.login_store
    order.login_store.return_value = "stored"
    factory = Mock(return_value=login)
    monkeypatch.setattr("digest.cloud_run.CodexLogin", factory)
    monkeypatch.setattr("digest.cloud_run._dispatch", order.dispatch)
    order.dispatch.return_value = True
    cloud = _login_cloud(tmp_path)

    with caplog.at_level("INFO", logger="digest.cloud_run"):
        assert run_job("daytime", cloud, _config(), "2026-07-05T06:00:00+00:00", state)

    factory.assert_called_once_with(cloud.codex_auth_secret_url, tmp_path / "codex", None)
    assert [call[0] for call in order.mock_calls] == [
        "acquire",
        "state",
        "login_restore",
        "dispatch",
        "login_store",
        "release",
    ]
    assert "codex_login event=stored job=daytime" in caplog.text


@pytest.mark.parametrize("job", ["relay", "backup"])
def test_jobs_that_never_call_the_model_leave_the_login_alone(job, tmp_path, monkeypatch):
    _seed_state_db(tmp_path)
    factory = Mock()
    monkeypatch.setattr("digest.cloud_run.CodexLogin", factory)
    monkeypatch.setattr("digest.cloud_run._dispatch", Mock(return_value=True))
    monkeypatch.setattr("digest.cloud_backup.copy_daily_backup", Mock())
    slot = "2026-07-05T04:15:00+00:00" if job == "backup" else "2026-07-05T19:40:00+00:00"
    state = Mock(lease_deadline=time.monotonic() + 60)

    assert run_job(job, _login_cloud(tmp_path), _config(), slot, state)

    factory.assert_not_called()


def test_unavailable_login_is_a_failure_line_but_the_job_still_runs(tmp_path, monkeypatch, caplog):
    from digest.codex_auth import CodexLoginError

    _seed_state_db(tmp_path)
    login = Mock()
    login.restore.side_effect = CodexLoginError("vault read failed: HTTPError")
    monkeypatch.setattr("digest.cloud_run.CodexLogin", Mock(return_value=login))
    dispatch = Mock(return_value=True)
    monkeypatch.setattr("digest.cloud_run._dispatch", dispatch)
    state = Mock(lease_deadline=time.monotonic() + 60)

    with caplog.at_level("INFO", logger="digest.cloud_run"):
        assert run_job(
            "patreon", _login_cloud(tmp_path), _config(), "2026-07-05T19:50:00+00:00", state
        )

    # Collectors keep their items; the model calls fail on their own.
    dispatch.assert_called_once()
    login.store.assert_not_called()
    assert (
        "cloud_job event=failure job=patreon error_type=CodexLoginUnavailable "
        "failure_stage=codex_login" in caplog.text
    )


def test_login_is_stored_when_the_job_fails_and_a_lost_refresh_is_a_failure_line(
    tmp_path, monkeypatch, caplog
):
    _seed_state_db(tmp_path)
    login = Mock()
    login.store.return_value = "failed"
    monkeypatch.setattr("digest.cloud_run.CodexLogin", Mock(return_value=login))
    monkeypatch.setattr("digest.cloud_run._dispatch", Mock(side_effect=RuntimeError("boom")))
    state = Mock(lease_deadline=time.monotonic() + 60)

    with caplog.at_level("INFO", logger="digest.cloud_run"), pytest.raises(RuntimeError):
        run_job("daily", _login_cloud(tmp_path), _config(), "2026-07-05T18:30:00+00:00", state)

    login.store.assert_called_once()
    state.release.assert_called_once()
    assert (
        "cloud_job event=failure job=daily error_type=CodexLoginNotStored "
        "failure_stage=codex_login" in caplog.text
    )


def test_restore_failure_never_dispatches_and_releases_lease(monkeypatch, tmp_path):
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    state = Mock(lease_deadline=time.monotonic() + 60)
    state.restore.side_effect = RuntimeError("corrupt state")
    dispatch = Mock(return_value=True)
    monkeypatch.setattr("digest.cloud_run._dispatch", dispatch)
    with pytest.raises(RuntimeError):
        run_job("relay", cloud, _config(), "2026-07-05T19:40:00+00:00", state)
    dispatch.assert_not_called()
    state.release.assert_called_once()
    assert not (tmp_path / "state.db").exists()


def test_renewal_loss_fences_immediately():
    state = Mock(lease_deadline=60)
    state.renew.side_effect = RuntimeError("lost lease")
    fence = Mock()
    watcher = LeaseWatchdog(state, fence, clock=lambda: 20)
    watcher.stopped.wait = Mock(return_value=False)
    watcher._renew()
    fence.assert_called_once()
    assert watcher.failed.is_set()


def test_runtime_budget_fences_and_logs_before_kill(caplog):
    state = Mock(lease_deadline=5000)
    fence = Mock()
    watcher = LeaseWatchdog(state, fence, clock=lambda: 0, job="daily")
    watcher.clock = lambda: 2100
    watcher.stopped.wait = Mock(return_value=False)
    fence.side_effect = lambda: watcher.stopped.wait.configure_mock(return_value=True)
    watcher._watch()
    fence.assert_called_once()
    assert "cloud_job event=failure job=daily error_type=RuntimeBudgetExceeded" in caplog.text
    assert "failure_stage=runtime" in caplog.text


async def test_stale_lease_prevents_mtproto_forward():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from digest.relay import _forward_one_chunk

    client = AsyncMock()
    with cloud_execution(CloudHooks(Mock(side_effect=RuntimeError("lease lost")), Mock())):
        with pytest.raises(CloudSafetyError):
            await _forward_one_chunk(
                client,
                object(),
                object(),
                None,
                123,
                [SimpleNamespace(id=1, action=None)],
                "mock",
            )
    client.assert_not_awaited()


@pytest.mark.parametrize(
    "job,hidden",
    [
        ("daytime", frozenset()),
        ("overnight", frozenset({"telegram"})),
        ("evening", frozenset({"telegram", "site"})),
    ],
)
def test_window_dispatch_preserves_hidden_channels(monkeypatch, job, hidden):
    from unittest.mock import AsyncMock

    run = AsyncMock(return_value=True)
    monkeypatch.setattr("digest.main._run", run)
    cfg = _config()
    assert _dispatch(job, cfg) is True
    run.assert_awaited_once_with(cfg, hidden)


def test_failed_work_retains_checkpoint_but_does_not_complete_slot(tmp_path, monkeypatch):
    db = connect(str(tmp_path / "state.db"))
    init_db(db)
    db.close()
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    state = Mock(lease_deadline=time.monotonic() + 60)
    slot = "2026-07-05T19:40:00+00:00"

    def dispatch(job, cfg):
        db = connect(cfg.state_db_path)
        commit_new_items(db, [], {("telegram", "group"): "100"})
        db.close()
        return False

    monkeypatch.setattr("digest.cloud_run._dispatch", dispatch)
    assert run_job("relay", cloud, _config(), slot, state) is False
    db = connect(str(tmp_path / "state.db"))
    assert not cloud_slot_completed(db, "relay", slot)
    assert get_cursors(db, "telegram") == {"group": "100"}
    db.close()
    assert state.checkpoint.call_count >= 3


def test_failed_summary_can_recover_persisted_items_without_duplicate_delivery(
    tmp_path, monkeypatch, caplog
):
    from digest import main, window_api
    from digest.codex_cli import CodexError

    cfg = replace(
        _config(),
        fallback_api_key="fixture",
        fallback_tasks=frozenset({"window"}),
        email_enabled=False,
        site_publish_url="https://site.example/ingest",
        site_ingest_key="mock",
        site_public_base="https://site.example",
    )
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    state = Mock(lease_deadline=time.monotonic() + 60)
    durable = sqlite3.connect(":memory:")
    init_db(durable)

    def restore():
        restored = sqlite3.connect(tmp_path / "state.db")
        durable.backup(restored)
        restored.close()

    state.restore.side_effect = restore
    state.checkpoint.side_effect = lambda db: db.backup(durable)
    item = Item(
        source="telegram",
        source_id="1:1",
        chat_id="1",
        author="mock",
        text="A collected story",
        url="https://t.me/example/1",
        fetched_at=datetime.now(UTC).isoformat(),
    )
    body = "**TL;DR:** A recovered story.\n\n## Updates\n\nA collected story."
    primary = Mock(
        side_effect=[
            CodexError(reason, "fixture", allowance_exhausted=reason == "usage_limit")
            for reason in ("cli_exit", "usage_limit", "usage_limit", "usage_limit", "usage_limit")
        ]
    )
    monkeypatch.setattr("digest.summarize.run_exec", primary)
    api = Mock(side_effect=[TimeoutError(), body])

    clock = Mock()
    clock.now.return_value = datetime(2026, 7, 5, 12, tzinfo=UTC)
    monkeypatch.setattr(window_api, "datetime", clock)

    def complete(key, prompt, timeout, model, effort):
        assert (model, effort) == ("gpt-6.3-astra", "medium")
        assert prompt == primary.call_args.args[0]
        assert (
            durable.execute(
                "SELECT COUNT(*) FROM window_api_reservations WHERE attempt_day = ?",
                (clock.now(UTC).date().isoformat(),),
            ).fetchone()[0]
            == 1
        )
        return api()

    monkeypatch.setattr(window_api, "_complete", complete)
    monkeypatch.setattr(main, "archive", Mock())
    site, telegram = Mock(), Mock()
    monkeypatch.setattr(deliver, "publish_to_site", site)
    monkeypatch.setattr(deliver, "send_telegram_tldr", telegram)

    client = Mock()
    client.is_connected.return_value = False
    monkeypatch.setattr(main, "TelegramClient", Mock(return_value=client))
    monkeypatch.setattr(main, "StringSession", Mock())
    monkeypatch.setattr(main, "_client_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(
        main.telegram_collector,
        "collect",
        AsyncMock(
            return_value=main.CollectResult(items=[item], cursor_updates={("telegram", "1"): "1"})
        ),
    )
    missed = datetime(2026, 7, 5, 12, tzinfo=UTC)
    slot = scheduled_slot("daytime", missed + timedelta(hours=1), catch_up_slot=missed)
    caplog.set_level("INFO")
    try:
        assert run_job("daytime", cloud, cfg, slot, state) is False
        assert (
            durable.execute("SELECT count(*) FROM items WHERE digest_id IS NULL").fetchone()[0] == 1
        )
        assert durable.execute("SELECT count(*) FROM digests").fetchone()[0] == 0
        assert get_cursors(durable, "telegram") == {"1": "1"}
        assert not cloud_slot_completed(durable, "daytime", slot)
        assert "failure_stage=summarization" in caplog.text
        site.assert_not_called()
        telegram.assert_not_called()

        api.assert_not_called()
        assert run_job("daytime", cloud, replace(cfg, fallback_api_key=None), slot, state) is False
        api.assert_not_called()
        assert run_job("daytime", cloud, cfg, slot, state) is False
        # Restoring on the next UTC day must still block the same edition.
        clock.now.return_value += timedelta(days=1)
        assert run_job("daytime", cloud, cfg, slot, state) is False
        assert api.call_count == 1
        slot = scheduled_slot("daytime", missed + timedelta(days=1))
        assert run_job("daytime", cloud, cfg, slot, state) is True
        assert durable.execute("SELECT count(*) FROM items").fetchone()[0] == 1
        assert (
            durable.execute("SELECT count(*) FROM items WHERE digest_id IS NULL").fetchone()[0] == 0
        )
        digest_id, site_done, telegram_done = durable.execute(
            "SELECT id, site_published, telegram_sent FROM digests"
        ).fetchone()
        assert (site_done, telegram_done) == (1, 1)
        assert get_delivery_intent(durable, digest_id, "telegram") == "confirmed"
        assert cloud_slot_completed(durable, "daytime", slot)

        assert run_job("daytime", cloud, cfg, slot, state) is True
        assert primary.call_count == 5
        assert api.call_count == 2
        provenance = json.loads(durable.execute("SELECT provenance FROM digests").fetchone()[0])
        assert provenance["summarize"] == {
            "model": window_api.MODEL,
            "effort": "medium",
            "fallback": True,
        }
        site.assert_called_once()
        telegram.assert_called_once()
    finally:
        durable.close()


def test_fence_exits_even_when_namespace_process_group_is_missing(monkeypatch):
    from digest.cloud_run import _fence_process_group

    kill = Mock(side_effect=ProcessLookupError("namespace PID 1"))
    exit_process = Mock(side_effect=SystemExit(70))
    monkeypatch.setattr("digest.cloud_run.os.killpg", kill)
    monkeypatch.setattr("digest.cloud_run.os._exit", exit_process)
    with pytest.raises(SystemExit) as result:
        _fence_process_group()
    assert result.value.code == 70
    exit_process.assert_called_once_with(70)


@pytest.mark.parametrize(
    "job", ["daytime", "overnight", "evening", "positions", "patreon", "relay"]
)
def test_cursor_lane_lease_contention_is_clean_skip_without_dispatch(job, tmp_path, monkeypatch):
    from digest.cloud_state import LeaseBusyError

    state = Mock()
    state.acquire.side_effect = LeaseBusyError("busy")
    dispatch = Mock()
    monkeypatch.setattr("digest.cloud_run._dispatch", dispatch)
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    assert run_job(job, cloud, _config(), "slot", state)
    dispatch.assert_not_called()
    state.restore.assert_not_called()
    state.release.assert_not_called()


@pytest.mark.parametrize("job", ["daily", "weekly", "backup"])
def test_aggregate_and_backup_lease_contention_requires_catchup(job, tmp_path):
    from digest.cloud_state import LeaseBusyError

    state = Mock()
    state.acquire.side_effect = LeaseBusyError("busy")
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    with pytest.raises(LeaseBusyError):
        run_job(job, cloud, _config(), "slot", state)


@pytest.mark.parametrize(
    "job", ["daytime", "overnight", "evening", "positions", "patreon", "relay"]
)
def test_late_cursor_lanes_skip_and_explicit_catchup_still_valid(job):
    hour, minute = {
        "daytime": (6, 0),
        "overnight": (0, 0),
        "evening": (18, 0),
        "positions": (1, 25),
        "patreon": (0, 50),
        "relay": (0, 40),
    }[job]
    due = datetime(2026, 7, 5, hour, minute, tzinfo=UTC)
    assert scheduled_slot(job, due + timedelta(minutes=11)) is None
    assert scheduled_slot(job, due + timedelta(minutes=11), catch_up_slot=due) == due.isoformat()


def test_backup_copy_failure_does_not_complete_slot(tmp_path, monkeypatch):
    db = connect(str(tmp_path / "state.db"))
    init_db(db)
    db.close()
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    state = Mock(lease_deadline=time.monotonic() + 60)
    monkeypatch.setattr(
        "digest.cloud_backup.copy_daily_backup", Mock(side_effect=RuntimeError("copy"))
    )
    with pytest.raises(RuntimeError):
        run_job("backup", cloud, _config(), "slot", state)
    db = connect(str(tmp_path / "state.db"))
    assert not cloud_slot_completed(db, "backup", "slot")
    db.close()
    state.release.assert_called_once()


@pytest.mark.parametrize(
    ("job", "age", "alerts"),
    [
        ("daytime", timedelta(hours=8), False),
        ("daytime", timedelta(hours=27), True),
        ("daytime", None, True),
        ("relay", timedelta(hours=27), False),
    ],
)
def test_daytime_reports_a_stale_backup_without_failing(
    job, age, alerts, tmp_path, monkeypatch, caplog
):
    db = connect(str(tmp_path / "state.db"))
    init_db(db)
    if age is not None:
        # An old slot completed late by hand counts from its completion time.
        db.execute(
            "INSERT INTO cloud_completed_slots VALUES ('backup', ?, ?)",
            ("2026-01-01T04:15:00+00:00", (datetime.now(UTC) - age).isoformat()),
        )
        db.commit()
    db.close()
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    state = Mock(lease_deadline=time.monotonic() + 60)
    dispatch = Mock(return_value=True)
    monkeypatch.setattr("digest.cloud_run._dispatch", dispatch)
    caplog.set_level("INFO")
    assert run_job(job, cloud, _config(), "2026-07-05T12:00:00+00:00", state) is True
    dispatch.assert_called_once()
    line = "cloud_job event=failure job=backup"
    assert (line in caplog.text) is alerts
    if alerts:
        assert "failure_stage=backup_stale" in caplog.text


def _window_attempt(conn, cfg, prompt):
    from digest.window_api import fallback_options

    return fallback_options(conn, cfg, "window")["fallback"](
        prompt, cfg.codex_model, cfg.codex_timeout_seconds, cfg.codex_effort
    )


def test_window_budget_is_shared_across_jobs_in_utc_month(conn, monkeypatch):
    from digest import window_api
    from digest.summarize import SummarizeError

    init_db(conn, window_api=True)
    api = Mock(return_value="body")
    monkeypatch.setattr(window_api, "_complete", api)
    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    monkeypatch.setattr(window_api, "datetime", clock)
    cfg = replace(_config(), fallback_api_key="fixture", fallback_tasks=frozenset({"window"}))

    with cloud_execution(CloudHooks(Mock(), Mock(), fallback_slot=("daytime", "one"))):
        with pytest.raises(SummarizeError, match="byte limit"):
            _window_attempt(conn, cfg, "é" * 140_001)
        for override in ({"codex_model": "gpt-other"}, {"codex_effort": "low"}):
            with pytest.raises(SummarizeError, match="pricing"):
                _window_attempt(conn, replace(cfg, **override), "input")
        _window_attempt(conn, cfg, "é" * 140_000)
    with cloud_execution(CloudHooks(Mock(), Mock(), fallback_slot=("evening", "two"))):
        _window_attempt(conn, cfg, "input")

    large, small = (
        row[0]
        for row in conn.execute("SELECT reserved_cents FROM window_api_reservations ORDER BY slot")
    )
    assert (small, large) == (103, 663)
    with conn:
        conn.execute(
            "INSERT INTO window_api_reservations VALUES (?, ?, ?, ?)",
            ("overnight", "legacy", "2026-12-01", 10_000 - large - 2 * small),
        )

    with cloud_execution(CloudHooks(Mock(), Mock(), fallback_slot=("overnight", "three"))):
        _window_attempt(conn, cfg, "input")
    assert (
        conn.execute("SELECT SUM(reserved_cents) FROM window_api_reservations").fetchone()[0]
        == 10_000
    )
    with cloud_execution(CloudHooks(Mock(), Mock(), fallback_slot=("daytime", "four"))):
        with pytest.raises(SummarizeError, match="budget"):
            _window_attempt(conn, cfg, "input")
    assert api.call_count == 3

    clock.now.return_value = datetime(2027, 1, 1, tzinfo=UTC)
    with cloud_execution(CloudHooks(Mock(), Mock(), fallback_slot=("daytime", "one"))):
        with pytest.raises(SummarizeError, match="reserved"):
            _window_attempt(conn, cfg, "input")
    with cloud_execution(CloudHooks(Mock(), Mock(), fallback_slot=("daytime", "four"))):
        _window_attempt(conn, cfg, "input")
    assert api.call_count == 4


def test_window_api_requires_successful_checkpoint(conn, monkeypatch):
    from digest import window_api

    init_db(conn, window_api=True)
    api = Mock(return_value="body")
    monkeypatch.setattr(window_api, "_complete", api)
    cfg = replace(_config(), fallback_api_key="fixture", fallback_tasks=frozenset({"window"}))
    hooks = CloudHooks(Mock(), Mock(side_effect=RuntimeError), fallback_slot=("overnight", "slot"))
    with cloud_execution(hooks), pytest.raises(CloudSafetyError):
        _window_attempt(conn, cfg, "input")
    api.assert_not_called()


def test_window_api_blocks_call_when_utc_month_changes_at_checkpoint(conn, monkeypatch):
    from digest import window_api
    from digest.summarize import SummarizeError

    init_db(conn, window_api=True)
    api = Mock(return_value="body")
    monkeypatch.setattr(window_api, "_complete", api)
    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
    monkeypatch.setattr(window_api, "datetime", clock)

    def advance_clock(_conn):
        clock.now.return_value = datetime(2027, 1, 1, tzinfo=UTC)

    hooks = CloudHooks(Mock(), advance_clock, fallback_slot=("overnight", "slot"))
    with cloud_execution(hooks), pytest.raises(SummarizeError, match="UTC month changed"):
        _window_attempt(
            conn,
            replace(_config(), fallback_api_key="fixture", fallback_tasks=frozenset({"window"})),
            "input",
        )
    api.assert_not_called()
    assert conn.execute("SELECT attempt_day FROM window_api_reservations").fetchone()[0] == (
        "2026-12-31"
    )


@pytest.mark.parametrize("status,reason", [(429, "HTTP 429"), (200, "invalid response")])
def test_window_api_failure_suppresses_private_response(conn, monkeypatch, status, reason):
    from digest import window_api
    from digest.summarize import SummarizeError

    init_db(conn, window_api=True)
    client = Mock()
    response = client.getresponse.return_value
    response.status = status
    response.read.return_value = (
        b'{"choices":[{"finish_reason":"length","message":{"content":"private"}}]}'
    )
    monkeypatch.setattr(window_api, "HTTPSConnection", Mock(return_value=client))
    with cloud_execution(CloudHooks(Mock(), Mock(), fallback_slot=("daytime", "slot"))):
        with pytest.raises(SummarizeError, match=reason) as exc:
            _window_attempt(
                conn,
                replace(
                    _config(), fallback_api_key="fixture", fallback_tasks=frozenset({"window"})
                ),
                "private",
            )
    assert "private" not in str(exc.value)
    client.request.assert_called_once()
    client.close.assert_called_once()


def test_window_api_wire_request_uses_pinned_standard_text_model(monkeypatch):
    from digest import window_api

    client = Mock()
    response = client.getresponse.return_value
    response.status = 200
    response.read.return_value = (
        b'{"choices":[{"finish_reason":"stop","message":{"content":"ok"}}]}'
    )
    factory = Mock(return_value=client)
    monkeypatch.setattr(window_api, "HTTPSConnection", factory)
    prompt = "Exact input \u2603\n"
    assert window_api._complete("fixture", prompt, 30, "gpt-6.3-astra", "medium") == "ok"
    factory.assert_called_once_with("api.openai.com", timeout=30)
    assert client.request.call_count == 1
    assert client.request.call_args.args == ("POST", "/v1/chat/completions")
    assert json.loads(client.request.call_args.kwargs["body"]) == {
        "model": "gpt-6.3-astra",
        "service_tier": "default",
        "store": False,
        "messages": [{"role": "user", "content": prompt}],
        "max_completion_tokens": 16384,
        "reasoning_effort": "medium",
    }
    client.close.assert_called_once()


def test_window_flag_cannot_enable_other_tasks(conn):
    from digest.window_api import TASK_JOBS, fallback_options

    cfg = replace(_config(), fallback_api_key="fixture", fallback_tasks=frozenset({"window"}))
    assert fallback_options(conn, cfg, "window") == {}
    for job in (
        "daytime",
        "overnight",
        "evening",
        "daily",
        "weekly",
        "patreon",
        "positions",
        "relay",
        "backup",
    ):
        with cloud_execution(CloudHooks(Mock(), Mock(), fallback_slot=(job, "slot"))):
            offered = {task for task in TASK_JOBS if fallback_options(conn, cfg, task)}
            assert offered == ({"window"} if job in {"daytime", "overnight", "evening"} else set())


def test_all_fallback_tasks_share_one_monthly_budget(conn, monkeypatch):
    from digest import window_api
    from digest.summarize import SummarizeError

    init_db(conn, window_api=True)
    cfg = replace(
        _config(), fallback_api_key="fixture", fallback_tasks=frozenset(window_api.TASK_JOBS)
    )
    api = Mock(return_value="body")
    monkeypatch.setattr(window_api, "_complete", api)
    verification = Mock(return_value=("verified", []))
    monkeypatch.setattr("digest.verify_api.complete_verification", verification)

    def attempt(job, task, post=""):
        with cloud_execution(CloudHooks(Mock(), Mock(), fallback_slot=(job, "slot"))):
            callback = window_api.fallback_options(conn, cfg, task, post)["fallback"]
            return callback(
                "text",
                cfg.translate_model if task == "translation" else cfg.codex_model,
                60,
                cfg.translate_effort if task == "translation" else cfg.codex_effort,
            )

    for job, task in (
        ("daytime", "window"),
        ("daily", "daily"),
        ("weekly", "weekly"),
        ("daily", "translation"),
        ("daily", "verification"),
        ("positions", "positions"),
    ):
        attempt(job, task)
    attempt("patreon", "patreon", "one")
    attempt("patreon", "patreon", "two")
    with pytest.raises(SummarizeError, match="reserved"):
        attempt("patreon", "patreon", "one")
    total, day = conn.execute(
        "SELECT SUM(reserved_cents), MAX(attempt_day) FROM window_api_reservations"
    ).fetchone()
    assert total == 7 * 103 + 2203
    with conn:
        conn.execute(
            "INSERT INTO window_api_reservations VALUES (?,?,?,?)",
            ("previous", "slot", day, 10000 - total),
        )
    with pytest.raises(SummarizeError, match="budget"):
        attempt("weekly", "translation")
    assert api.call_count == 7
    verification.assert_called_once()


def _club_trigger_config() -> Config:
    return replace(
        _config(),
        club_after_url="https://klub.kriptovadasz.hu/c/bitcoin/cutover",
        club_trigger_url="https://marker.example",
        club_trigger_token="fixture-token",
    )


@pytest.mark.parametrize(
    "job,slot,pending,expects_run,expects_probe,expects_error",
    [
        ("patreon", None, 3, False, False, False),
        ("patreon", "2026-07-05T05:50:00+00:00", None, False, True, False),
        ("patreon", "2026-07-05T05:50:00+00:00", 3, True, True, False),
        ("patreon", "2026-07-05T06:50:00+00:00", None, True, True, False),
        ("patreon", "2026-07-05T06:50:00+00:00", "error", True, True, False),
        ("patreon", "2026-07-05T05:50:00+00:00", "error", False, True, True),
        ("relay", "2026-07-05T05:40:00+00:00", "error", True, False, False),
        ("patreon", "2026-07-05T05:50:00+00:00", "preflight", True, False, False),
    ],
)
def test_club_marker_gate_precedes_cloud_state(
    monkeypatch, caplog, job, slot, pending, expects_run, expects_probe, expects_error
):
    from digest import cloud_run, club_trigger

    cfg = _club_trigger_config()
    if pending == "preflight":
        cfg = replace(cfg, club_after_url="")
    cloud = CloudConfig("https://digeststore.blob.core.windows.net", "digest")
    state = Mock()
    run = Mock(return_value=True)
    state_factory = Mock(return_value=state)
    probe = Mock(return_value=pending)
    if pending == "error":
        probe.side_effect = club_trigger.ClubTriggerError(cfg.club_trigger_token)
    monkeypatch.setattr("sys.argv", ["cloud_run", job])
    monkeypatch.setattr(cloud_run, "scheduled_slot", Mock(return_value=slot))
    monkeypatch.setattr(Config, "from_env", Mock(return_value=cfg))
    monkeypatch.setattr(CloudConfig, "from_env", Mock(return_value=cloud))
    monkeypatch.setattr(cloud_run.CloudState, "from_account_url", state_factory)
    monkeypatch.setattr(cloud_run, "run_job", run)
    monkeypatch.setattr(club_trigger, "pending_generation", probe)
    monkeypatch.setattr(cloud_run.os, "getpgrp", cloud_run.os.getpid)
    monkeypatch.setattr(cloud_run.signal, "signal", Mock())

    if expects_error:
        with pytest.raises(SystemExit) as exc:
            cloud_run.main()
        assert exc.value.code == 1
    else:
        cloud_run.main()

    assert probe.call_count == int(expects_probe)
    assert state_factory.call_count == run.call_count == int(expects_run)
    assert cfg.club_trigger_token not in caplog.text
    if expects_run:
        kwargs = {"club_generation": 3} if pending == 3 else {}
        run.assert_called_once_with(job, cloud, cfg, slot, state, **kwargs)


@pytest.mark.parametrize(
    "outcome,expected_ack,expected_ok",
    [
        ("new", True, True),
        ("quiet", False, True),
        ("failed", False, False),
        ("disabled", False, True),
        ("completed", False, True),
        ("busy", False, True),
        ("checkpoint_failed", False, None),
        ("ack_failed", True, False),
    ],
)
def test_club_ack_only_after_successful_durable_collection(
    tmp_path, monkeypatch, outcome, expected_ack, expected_ok
):
    from digest import cloud_run, club_trigger
    from digest.cloud_state import LeaseBusyError

    cfg = _club_trigger_config()
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    state = Mock(lease_deadline=time.monotonic() + 60)
    slot = "2026-07-05T06:50:00+00:00"
    ack = Mock()
    if outcome == "ack_failed":
        ack.side_effect = club_trigger.ClubTriggerError("unavailable")
    monkeypatch.setattr(club_trigger, "acknowledge_generation", ack)
    if outcome == "busy":
        state.acquire.side_effect = LeaseBusyError("busy")
    if outcome == "completed":
        database = connect(str(tmp_path / "state.db"))
        init_db(database)
        complete_cloud_slot(database, "patreon", slot)
        database.close()

    def dispatch(job, cfg, *, report_club_collection):
        if outcome != "disabled":
            report_club_collection(outcome != "quiet")
        if outcome == "checkpoint_failed":
            state.checkpoint.side_effect = RuntimeError("checkpoint failed")
        return outcome != "failed"

    monkeypatch.setattr(cloud_run, "_dispatch", dispatch)

    if expected_ok is None:
        with pytest.raises(CloudSafetyError, match="checkpoint failed"):
            run_job("patreon", cloud, cfg, slot, state, club_generation=7)
    else:
        assert run_job("patreon", cloud, cfg, slot, state, club_generation=7) is expected_ok
    if expected_ack:
        ack.assert_called_once_with(cfg.club_trigger_url, cfg.club_trigger_token, 7)
    else:
        ack.assert_not_called()


def test_daily_reconciliation_retires_only_a_previously_seen_quiet_generation(
    tmp_path, monkeypatch
):
    from digest import cloud_run, club_trigger

    cfg = _club_trigger_config()
    cloud = CloudConfig(
        "https://digeststore.blob.core.windows.net", "digest", data_dir=str(tmp_path)
    )
    state = Mock(lease_deadline=time.monotonic() + 60)
    ack = Mock()
    monkeypatch.setattr(club_trigger, "acknowledge_generation", ack)

    def dispatch(job, cfg, *, report_club_collection):
        report_club_collection(False)
        return True

    monkeypatch.setattr(cloud_run, "_dispatch", dispatch)

    assert run_job("patreon", cloud, cfg, "2026-07-05T04:50:00+00:00", state, club_generation=7)
    assert run_job("patreon", cloud, cfg, "2026-07-05T05:50:00+00:00", state, club_generation=7)
    ack.assert_not_called()

    # A new email exactly at reconciliation receives the same first-quiet delay.
    assert run_job("patreon", cloud, cfg, "2026-07-05T06:50:00+00:00", state, club_generation=8)
    ack.assert_not_called()
    assert run_job("patreon", cloud, cfg, "2026-07-06T06:50:00+00:00", state, club_generation=8)
    ack.assert_called_once_with(cfg.club_trigger_url, cfg.club_trigger_token, 8)
