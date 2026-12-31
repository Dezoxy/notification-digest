"""Scheduled Azure jobs with leased SQLite snapshots and explicit UTC slots."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from digest import cloud_context, club_trigger
from digest.cloud_state import CloudState, LeaseBusyError
from digest.codex_auth import CodexLogin, CodexLoginError
from digest.config import CloudConfig, Config
from digest.state import (
    cloud_slot_completed,
    commit_new_items,
    complete_cloud_slot,
    connect,
    get_cursors,
    init_db,
    last_cloud_completion,
)
from digest.window_api import WINDOW_JOBS, enabled_for_job

logger = logging.getLogger(__name__)
JOBS = (
    "daytime",
    "overnight",
    "evening",
    "daily",
    "weekly",
    "positions",
    "patreon",
    "relay",
    "backup",
)
CURSOR_JOBS = WINDOW_JOBS | {"positions", "patreon", "relay"}
# Jobs that call the model and therefore need the Codex login.
MODEL_JOBS = frozenset(JOBS) - {"relay", "backup"}
_GRACE = timedelta(minutes=10)
_CLUB_RECONCILIATION_HOUR = 6
_CLUB_TRIGGER_SCOPE = "club-trigger-observed"
# The backup is due at 04:15 UTC. `daytime` runs at 06:00 and 12:00 UTC, so a
# missed backup is reported by the 12:00 run at the latest.
_BACKUP_CHECK_JOB = "daytime"
_BACKUP_MAX_AGE = timedelta(hours=26)


def scheduled_slot(job: str, now: datetime, *, catch_up_slot: datetime | None = None) -> str | None:
    """Return the due UTC slot, rejecting wrong DST candidates before any lease."""
    if job not in JOBS or now.tzinfo is None:
        raise ValueError("invalid job or timezone")
    candidate = catch_up_slot or now
    if candidate.tzinfo is None:
        raise ValueError("catch-up slot must include its UTC offset")
    candidate = candidate.astimezone(UTC)
    if catch_up_slot is not None:
        if candidate > now.astimezone(UTC) or candidate.second or candidate.microsecond:
            raise ValueError("catch-up slot must be an elapsed exact scheduled minute")
    minute = {
        "daytime": 0,
        "overnight": 0,
        "evening": 0,
        "daily": 30,
        "weekly": 45,
        "positions": 25,
        "patreon": 50,
        "relay": 40,
        "backup": 15,
    }[job]
    # Look back across an hour boundary so a late :50 execution can start at :00.
    slot = candidate.replace(minute=minute, second=0, microsecond=0)
    if slot > candidate:
        slot -= timedelta(hours=1)
    valid = True
    if job == "daytime":
        valid = slot.hour in (6, 12)
    elif job == "overnight":
        valid = slot.hour == 0
    elif job == "evening":
        valid = slot.hour == 18
    elif job == "positions":
        valid = slot.hour in (1, 5, 9, 13, 17, 21)
    elif job == "backup":
        valid = slot.hour == 4
    elif job in ("daily", "weekly"):
        local = slot.astimezone(ZoneInfo("Europe/Budapest"))
        valid = (local.hour, local.minute) == ((20, 30) if job == "daily" else (21, 45))
        if job == "weekly":
            valid = valid and local.weekday() == 6
    if catch_up_slot is not None:
        if not valid or slot != candidate:
            raise ValueError("catch-up slot does not match the job schedule")
    elif not valid:
        return None
    elif candidate - slot > _GRACE:
        if job in CURSOR_JOBS:
            logger.info("cloud_job event=skipped job=%s reason=late_start", job)
            return None
        raise ValueError(
            "scheduled job started after its ten-minute grace; explicit catch-up required"
        )
    return slot.isoformat()


class LeaseWatchdog:
    """Renew independently and kill this process group before the lease expires."""

    def __init__(
        self,
        state: CloudState,
        fence: Callable[[], None],
        *,
        clock: Callable[[], float] = time.monotonic,
        job: str = "operator",
    ) -> None:
        self.state = state
        self.fence = fence
        self.clock = clock
        self.job = job
        self.run_deadline = clock() + 35 * 60
        self.stopped = threading.Event()
        self.failed = threading.Event()
        self.threads: list[threading.Thread] = []

    def guard(self) -> None:
        if (
            self.failed.is_set()
            or self.clock() >= self.state.lease_deadline - 10
            or self.clock() >= self.run_deadline
        ):
            raise RuntimeError("lease is not proven safe")
        self.state.check_lease()

    def start(self) -> None:
        for target in (self._renew, self._watch):
            thread = threading.Thread(target=target, daemon=True)
            self.threads.append(thread)
            thread.start()

    def _fail(self, reason: str = "LeaseLost") -> None:
        if not self.failed.is_set():
            self.failed.set()
            logger.error(
                "cloud_job event=failure job=%s error_type=%s failure_stage=%s",
                self.job,
                reason,
                "runtime" if reason == "RuntimeBudgetExceeded" else "lease",
            )
            self.fence()

    def _renew(self) -> None:
        while not self.stopped.wait(15):
            try:
                self.state.renew()
            except Exception:
                self._fail()
                return

    def _watch(self) -> None:
        while not self.stopped.wait(0.5):
            if self.clock() >= self.run_deadline:
                self._fail("RuntimeBudgetExceeded")
                return
            if self.clock() >= self.state.lease_deadline - 10:
                self._fail()
                return

    def stop(self) -> None:
        self.stopped.set()
        for thread in self.threads:
            thread.join(timeout=1)


def _fence_process_group() -> None:
    # The CLI inherits this group. Killing the whole group closes Telethon and
    # the active Codex process even when a SDK call or send is blocked.
    # Namespace PID 1 can report ESRCH for its apparent process group. Exiting
    # PID 1 tears down the container and its children; never leave the watchdog
    # thread dead while a stale worker continues sending.
    try:
        os.killpg(os.getpid(), signal.SIGKILL)
    finally:
        os._exit(70)


def _dispatch(
    job: str, cfg: Config, *, report_club_collection: Callable[[bool], None] | None = None
) -> bool:
    from digest import main as application

    cloud_context.guard()
    if job == "daily":
        return application.run_daily(cfg)
    if job == "weekly":
        return application.run_weekly(cfg)
    if job == "positions":
        return application.run_positions(cfg)
    if job == "patreon":
        if report_club_collection is not None:
            return application.run_patreon(cfg, report_club_collection=report_club_collection)
        return application.run_patreon(cfg)
    if job == "relay":
        return application.run_relay(cfg)
    hidden = {"overnight": frozenset({"telegram"}), "evening": frozenset({"telegram", "site"})}.get(
        job, frozenset()
    )
    return asyncio.run(application._run(cfg, hidden))


def _restore_codex_login(job: str, cloud: CloudConfig) -> CodexLogin | None:
    """Restore the Codex login for a job that calls the model; None when there is none.

    A login that cannot be restored does not stop the job: collectors still
    run and keep their items, and the model calls then fail on their own, as
    they did when the previous CLI's token was invalid. The failure line is
    what the Azure `failures` alert reads.
    """
    if job not in MODEL_JOBS or cloud.codex_auth_secret_url is None or cloud.codex_home is None:
        return None
    login = CodexLogin(
        cloud.codex_auth_secret_url, Path(cloud.codex_home), cloud.identity_client_id
    )
    try:
        login.restore()
    except CodexLoginError as exc:
        logger.error(
            "cloud_job event=failure job=%s error_type=CodexLoginUnavailable "
            "failure_stage=codex_login detail=%s",
            job,
            exc,
        )
        return None
    return login


def _store_codex_login(job: str, login: CodexLogin) -> None:
    """Store a refreshed login back while the lease is still held."""
    outcome = login.store()
    if outcome == "failed":
        logger.error(
            "cloud_job event=failure job=%s error_type=CodexLoginNotStored "
            "failure_stage=codex_login",
            job,
        )
    else:
        logger.info("codex_login event=%s job=%s", outcome, job)


def _report_stale_backup(conn: sqlite3.Connection, now: datetime) -> None:
    """Log the failure line the Azure `failures` alert reads; never fail this job.

    A backup that never starts logs nothing itself, so another job must notice.
    """
    last = last_cloud_completion(conn, "backup")
    if last is None or now - last > _BACKUP_MAX_AGE:
        logger.error(
            "cloud_job event=failure job=backup failure_stage=backup_stale last_success=%s",
            last.isoformat() if last else "never",
        )


def run_job(
    job: str,
    cloud: CloudConfig,
    cfg: Config,
    slot: str,
    state: CloudState,
    *,
    club_generation: int | None = None,
) -> bool:
    """Restore one lineage, run the existing mode and durably mark its slot."""
    if job not in JOBS:
        raise ValueError("unsupported cloud job")
    started = time.monotonic()
    try:
        state.acquire()
    except LeaseBusyError:
        if job not in CURSOR_JOBS:
            raise
        logger.info("cloud_job event=skipped job=%s slot=%s reason=lease_busy", job, slot)
        return True
    watchdog = LeaseWatchdog(state, _fence_process_group, job=job)
    watchdog.start()
    conn = None
    login = None
    failures: list[cloud_context.FailureStage] = []
    try:
        state.restore()
        login = _restore_codex_login(job, cloud)
        data_dir = Path(cloud.data_dir)
        cfg = replace(
            cfg,
            state_db_path=str(data_dir / "state.db"),
            archive_dir=str(data_dir / "archive"),
            x_cookies_path=str(data_dir / "x-cookies.json") if cfg.x_enabled else None,
        )
        conn = connect(cfg.state_db_path)
        # Upgrade once before installing hooks, then persist the complete schema.
        fallback_enabled = enabled_for_job(cfg, job)
        init_db(conn, window_api=fallback_enabled)
        with cloud_context.cloud_execution(
            cloud_context.CloudHooks(
                watchdog.guard,
                state.checkpoint,
                failures.append,
                (job, slot) if fallback_enabled else None,
            )
        ):
            cloud_context.checkpoint(conn)
            if job == _BACKUP_CHECK_JOB:
                _report_stale_backup(conn, datetime.now(UTC))
            if cloud_slot_completed(conn, job, slot):
                logger.info("cloud_job event=already_completed job=%s slot=%s", job, slot)
                return True
            club_collected: bool | None = None
            if job == "backup":
                state.checkpoint(conn, daily_backup=True)
                from digest.cloud_backup import copy_daily_backup

                # Copy first: prune refuses to delete when any retained index is
                # unreadable, and that must not cost the independent backup.
                copy_daily_backup(state, cloud)
                state.prune()
                ok = True
            elif job == "patreon" and club_generation is not None:

                def report_club_collection(new_articles: bool) -> None:
                    nonlocal club_collected
                    club_collected = new_articles

                ok = _dispatch(job, cfg, report_club_collection=report_club_collection)
            else:
                ok = _dispatch(job, cfg)
            cloud_context.checkpoint(conn)
            failure_stage = "none" if ok else (failures[-1] if failures else "application")
            if ok and club_generation is not None and club_collected is not None:
                try:
                    _finish_club_trigger(conn, cfg, slot, club_generation, club_collected)
                except club_trigger.ClubTriggerError:
                    ok = False
                    failure_stage = "club_trigger"
            if ok:
                complete_cloud_slot(conn, job, slot)
            logger.info(
                "cloud_job event=%s job=%s slot=%s duration_seconds=%.2f failure_stage=%s",
                "success" if ok else "failure",
                job,
                slot,
                time.monotonic() - started,
                failure_stage,
            )
            return ok
    finally:
        if login is not None:
            _store_codex_login(job, login)
        if conn is not None:
            conn.close()
        watchdog.stop()
        state.release()


def _finish_club_trigger(
    conn: sqlite3.Connection, cfg: Config, slot: str, generation: int, new_articles: bool
) -> None:
    # A quiet first read may precede publication. A later daily reconciliation
    # can retire a marker we already checked successfully without articles.
    if not new_articles:
        observed = get_cursors(conn, "patreon").get(_CLUB_TRIGGER_SCOPE)
        if observed != str(generation):
            commit_new_items(conn, [], {("patreon", _CLUB_TRIGGER_SCOPE): str(generation)})
            return
        if not _is_club_reconciliation(slot):
            return
    cloud_context.guard()
    club_trigger.acknowledge_generation(cfg.club_trigger_url, cfg.club_trigger_token, generation)


def _is_club_reconciliation(slot: str) -> bool:
    return datetime.fromisoformat(slot).hour == _CLUB_RECONCILIATION_HOUR


def main() -> None:
    """Strict cloud entrypoint; wrong timezone candidates exit without work."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=JOBS)
    parser.add_argument("--catch-up-slot", type=datetime.fromisoformat)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        slot = scheduled_slot(args.job, datetime.now(UTC), catch_up_slot=args.catch_up_slot)
        if slot is None:
            logger.info("cloud_job event=not_due job=%s", args.job)
            return
        cfg = Config.from_env()
        club_generation = None
        if args.job == "patreon" and cfg.club_after_url and cfg.club_trigger_url:
            reconcile = _is_club_reconciliation(slot)
            try:
                club_generation = club_trigger.pending_generation(
                    cfg.club_trigger_url, cfg.club_trigger_token
                )
            except club_trigger.ClubTriggerError:
                logger.error("cloud_job event=failure job=patreon failure_stage=club_trigger")
                if not reconcile:
                    raise SystemExit(1) from None
            if club_generation is None and not reconcile:
                logger.info("cloud_job event=skipped job=patreon slot=%s reason=club_quiet", slot)
                return
        cloud = CloudConfig.from_env()
        if os.getpgrp() != os.getpid():
            os.setsid()
        signal.signal(signal.SIGTERM, lambda *_: _fence_process_group())
        state = CloudState.from_account_url(
            cloud.account_url,
            cloud.container,
            namespace=cloud.namespace,
            data_dir=cloud.data_dir,
            managed_identity_client_id=cloud.identity_client_id,
            state_format=cloud.state_format,
        )
        if club_generation is None:
            ok = run_job(args.job, cloud, cfg, slot, state)
        else:
            ok = run_job(args.job, cloud, cfg, slot, state, club_generation=club_generation)
        if not ok:
            raise SystemExit(1)
    except (Exception, cloud_context.CloudSafetyError) as exc:
        logger.error(
            "cloud_job event=failure job=%s error_type=%s failure_stage=entrypoint",
            args.job,
            type(exc).__name__,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
