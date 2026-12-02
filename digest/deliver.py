"""Channel delivery: per-channel senders, the per-digest channel loop, the
pending-retry pass, and the run-scoped Telegram circuit breaker.

Owns getting an already-recorded digest out the door across its three
channels (email, site, Telegram) -- summarizing and durably persisting a
digest in the first place is main.py's job (see its `_deliver`/`run_daily`),
this module only ever operates on a `digest_id` that already exists in the
`digests` table. Every one of main.py's run modes (`_deliver` for the 6-hourly window cycle,
`run_daily`, `run_weekly`, `run_patreon`, `run_positions`) composes
`deliver_pending` and `deliver_channels` from here after producing a digest,
threading its own `TelegramRunState` instance through both calls in the same
run (see that class's docstring for why one shared instance per run
matters). A window run may additionally pass a set of HIDDEN channels
through from its `hide:` argv (see main.py's `_parse_hidden_channels`):
those channels are skipped for the digest that run produces, and nothing
else about the digest changes.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import urllib.error
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from digest import cloud_context
from digest.config import Config
from digest.emailer import localize_tldr_label_hu, render_body_html, send_digest
from digest.publish import (
    TelegramPartialSend,
    TelegramSendError,
    derive_topics,
    parse_failed_sources,
    publish_lane_post,
    publish_to_site,
    send_telegram_post,
    send_telegram_tldr,
    send_telegram_tracker,
)
from digest.state import (
    clear_digest_connector_pending,
    get_arc_keys,
    get_connector_pending_digests,
    get_daily_allowed_urls,
    get_delivery_intent,
    get_deltas,
    get_digest_item_urls,
    get_digest_post_link,
    get_digest_provenance,
    get_digest_source_counts,
    get_pending_digests,
    get_unsynced_arc_contexts,
    get_weekly_allowed_urls,
    mark_arc_contexts_synced,
    mark_digest_sent,
    mark_digest_site_published,
    mark_digest_telegram_sent,
    set_delivery_intent,
)

# A Telegram TL;DR notification is a REAL-TIME ping, not an archive record --
# announcing a stale digest is pure noise. 24h = 4 digest windows at the
# 6-hourly cadence: generous for ordinary retry-after-a-failed-run catch-up,
# far below "archive dump" territory. Site and email are deliberately NOT
# windowed -- the site is an archive and SHOULD backfill every pending
# digest regardless of age; only a live-ping channel needs this guard.
#
# Track the run interval if it changes: this was 12h while the timer ran
# 3-hourly (homelab's myapps_digest_on_calendar). What the guard is really
# sized for is "a few consecutive failed runs of catch-up" -- at 6h, holding
# 12h would have cut that from ~3 retries to ~1. Widening the window does NOT
# meaningfully weaken the flood protection this guard exists for: the bound
# on a backlog blast is windows-admitted, not hours, and that is still 4 --
# far below the ~20 sends that tripped Telegram's 429 in the incident. GUARD 2
# (the per-run 429 circuit breaker) is the real backstop for the blast case.
# Full incident story (why this exists at all):
# docs/incidents/2026-08-06-telegram-flood.md
_TELEGRAM_MAX_AGE = timedelta(hours=24)

# Channel name -> the state.py helper that stamps its "resolved" flag. Used
# only by the `hidden` path in deliver_channels; the normal delivery paths
# call these directly inside their own _deliver_* helper, next to the send
# they are recording.
_MARK_CHANNEL_DONE = {
    "email": mark_digest_sent,
    "site": mark_digest_site_published,
    "telegram": mark_digest_telegram_sent,
}

logger = logging.getLogger(__name__)


def _begin_cloud_send(conn: sqlite3.Connection, digest_id: int, channel: str) -> bool:
    if not cloud_context.active():
        return True
    cloud_context.guard()
    status = get_delivery_intent(conn, digest_id, channel)
    if status in {"inflight", "uncertain"}:
        set_delivery_intent(conn, digest_id, channel, "uncertain")
        logger.error(
            "cloud delivery uncertain: digest=%d channel=%s; manual reconciliation required",
            digest_id, channel,
        )
        return False
    set_delivery_intent(conn, digest_id, channel, "inflight")
    return True


def _cloud_send_outcome(
    conn: sqlite3.Connection, digest_id: int, channel: str, status: str
) -> None:
    if cloud_context.active():
        set_delivery_intent(conn, digest_id, channel, status)


def digest_meta(conn: sqlite3.Connection, digest_id: int) -> tuple[int, str, str | None, str]:
    """Fetch (item_count, created_at, body_md_hu, kind) for an existing digest row.

    Used by the pending-resend path in `deliver_pending`: `get_pending_digests`
    returns just `(digest_id, body_md, done, kind)` (see its docstring), so a
    pending digest's item_count/created_at/body_md_hu -- needed for the email
    subject, the site/Telegram channels' payloads, and the site channel's
    optional Hungarian fields respectively -- have to be read back
    separately. This is also how a pending resend automatically carries its
    Hungarian translation forward with no extra wiring: `body_md_hu` was
    already durably stored by `create_digest` at this digest's original
    creation (or is NULL if translation was disabled/failed then), so simply
    reading the row back here reproduces it exactly, without this function
    needing to know anything about `translate_digest` or TRANSLATE_HU_ENABLED
    itself. The fresh-digest path also calls this (after `create_digest`) to
    read back `created_at` on the SAME clock convention pending digests use,
    even though it already computed `body_md_hu` moments earlier -- reading
    it back here rather than threading the local variable through keeps both
    paths going through one code path for this data.

    `kind` ("window", "daily", or "weekly") is returned alongside the other three
    fields for the identical reason `get_pending_digests` now exposes it:
    `_deliver_telegram` needs to know which digest kind it's sending in
    order to pick the right Telegram thread (digest/config.py's
    `telegram_daily_thread_id`/`telegram_weekly_thread_id` vs
    `telegram_notify_thread_id`), and that decision must be correct on BOTH
    the fresh-digest path (which already knows the kind it just created) and
    the pending-resend path (which does not, until it reads the row back
    here).
    """
    row = conn.execute(
        "SELECT item_count, created_at, body_md_hu, kind FROM digests WHERE id = ?", (digest_id,)
    ).fetchone()
    return row[0], row[1], row[2], row[3]


def _deliver_email(
    conn: sqlite3.Connection,
    cfg: Config,
    digest_id: int,
    body_md: str,
    item_count: int,
    allowed_urls: Collection[str],
) -> bool:
    """Render+send the email channel for one digest. Returns True on success.

    Subject and the HTML masthead's `generated_at_label` are both rendered
    from THIS RUN's own clock (`datetime.now(UTC)`), not the digest's
    `created_at` -- exactly like the pre-multi-channel `_send_and_finalize`
    did, including for a pending resend: the reader should see when the
    email actually went out, not when the digest was originally summarized.
    Both are converted to Europe/Budapest at this render-time boundary per
    CLAUDE.md (storage stays UTC).

    On failure the digest row is left `email_sent = 0` (the caller never
    marks this channel), so the next run's `get_pending_digests` pass
    retries EXACTLY this channel -- site/Telegram, if also enabled, are
    unaffected either way (see `deliver_channels`). Only the exception's
    type name is logged, never its message: SMTP errors can echo
    credentials or message content.
    """
    now_local = datetime.now(UTC).astimezone(ZoneInfo("Europe/Budapest"))
    subject = f"digest: {item_count} items · {now_local:%Y-%m-%d %H:%M}"
    # %-d (no leading zero) is a glibc/BSD strftime extension, not POSIX --
    # but it's the same extension on both macOS (BSD libc) and the Linux
    # container this actually deploys to (glibc), so it's safe here despite
    # not being portable in general.
    generated_at_label = f"{now_local:%a, %b %-d · %H:%M}"
    if not _begin_cloud_send(conn, digest_id, "email"):
        return False
    try:
        send_digest(
            cfg.smtp_host,
            cfg.smtp_port,
            cfg.smtp_user,
            cfg.smtp_password,
            cfg.digest_from,
            cfg.digest_from_name,
            cfg.digest_to,
            subject,
            body_md,
            allowed_urls,
            generated_at_label,
        )
    except Exception as exc:
        _cloud_send_outcome(conn, digest_id, "email", "uncertain")
        logger.error("email delivery failed for digest %d: %s", digest_id, type(exc).__name__)
        return False

    mark_digest_sent(conn, digest_id)
    _cloud_send_outcome(conn, digest_id, "email", "confirmed")
    return True


def _deliver_site(
    conn: sqlite3.Connection,
    cfg: Config,
    digest_id: int,
    body_md: str,
    item_count: int,
    created_at: str,
    allowed_urls: Collection[str],
    body_md_hu: str | None = None,
    kind: str = "window",
) -> bool:
    """Render+publish the site channel for one digest. Returns True on success.

    `render_body_html` is called here (not passed in) so the site channel
    always gets HTML rendered against ITS OWN correctly-scoped
    `allowed_urls` -- the digest's own stamped item URLs, identical to what
    the email channel's HTML part uses (see digest/emailer.py's
    `render_body_html` docstring: both channels must show the same
    sanitized content, byte-for-byte).

    `body_md_hu`, when not None, is rendered to HTML here too (same
    `render_body_html` call, same `allowed_urls` -- a translation must not
    invent new links, so it is checked for provenance against the identical
    URL set the English body is) and both are handed to `publish_to_site`,
    which decides whether to include them in the ingest payload (see that
    function's "all three or none" contract). This mirrors the English
    body's own division of labor exactly: THIS function renders HTML for
    both languages, `publish_to_site` derives the summary fields
    (tldr/tldr_hu, section_count, has_attention) from whichever markdown
    bodies it's given -- there is no markdown rendering inside
    digest/publish.py at all, for either language.

    The Hungarian HTML additionally gets `localize_tldr_label_hu` applied
    (digest/emailer.py) -- owner decision: the Hungarian site page must read
    fully Hungarian, including the TL;DR callout's visible label, even
    though the underlying MARKDOWN keeps the literal English "**TL;DR:**"
    marker unchanged (see that function's own docstring for why the marker
    itself must never be touched). This is applied ONLY to `body_html_hu`,
    never to the English `body_html` above -- the English site page, the
    email, and the Telegram TL;DR message (which reads `extract_tldr` off
    the ENGLISH `body_md` regardless of whether a translation exists at all,
    see `_deliver_telegram`) all keep the English label untouched.

    On failure the digest row is left `site_published = 0`, so the next
    run's `get_pending_digests` pass retries exactly this channel -- and,
    per `deliver_channels`'s ordering contract, Telegram is skipped THIS
    run for this digest too (it links to the site page this call just
    failed to publish). An `HTTPError` logs its status code; every other
    failure logs only the exception's type name. Never the exception's
    message, the request URL, or the response body (digest/publish.py's
    `publish_to_site` never logs either itself) -- the status code is safe
    here only because this channel's `x-ingest-key` rides in a HEADER, so
    neither it nor the URL it came from carries a secret.

    ONE failure shape does not follow that all-or-nothing rule: an HTTP 400
    on a payload that carried a non-empty `arc_contexts` is retried ONCE
    with that field dropped, and a digest published that way counts as
    published (`site_published = 1`, Telegram proceeds normally). A 400 is
    the site's validator rejecting the payload, so the ordinary
    retry-next-run model degenerates into fail-forever -- the next run
    re-sends the identical rejected bytes. `arc_contexts` is the only field
    worth sacrificing to break that: optional, decoration rather than
    content, and the only one whose size tracks deployment age instead of
    this digest (see `get_unsynced_arc_contexts`). The degraded publish logs at
    ERROR despite succeeding, because the contract mismatch behind it heals
    on its own no more than the 400 did. 401/5xx, and a 400 with nothing in
    `arc_contexts`, are NOT retried -- dropping a field cannot help those.

    `kind` ("window", "daily", or "weekly", default "window") is threaded straight
    through to `publish_to_site`'s own `kind` payload field unchanged -- see
    that function's docstring for why the site wants it (badging a daily
    brief distinctly). The caller (`deliver_channels`) always passes the
    digest's own actual stored kind; the default here only covers a caller
    that doesn't care to pass it, matching this codebase's habit of
    defaulting "window" everywhere `kind` was retrofitted onto an existing
    signature.

    Also computes `source_counts` (digest/state.py's
    `get_digest_source_counts`), `failed_sources` (digest/publish.py's
    `parse_failed_sources`, parsed off this same `body_md`), and `topics`
    (digest/publish.py's `derive_topics`, also derived off this same
    `body_md`) and forwards all three to `publish_to_site`, which decides
    whether to include each in the payload. All three are derived HERE,
    from `conn`/`digest_id`/`body_md`, rather than threaded in by the
    caller -- this covers the fresh-digest and pending-resend delivery
    paths identically, since both ultimately call this same function with
    the digest's own `digest_id`/`body_md`. `topics` is deliberately
    derived from the ENGLISH `body_md` only, never `body_md_hu` -- the site
    stores one topics list per digest, and `derive_topics`' slug-stability
    contract (see its own docstring) needs one single, stable source of
    heading text to fold, not two independently-translated ones that could
    fold to different slugs for what is really the same story.

    `deltas` (PLAN.md §11.3) is READ BACK from the `deltas` table
    (digest/state.py's `get_deltas`), unlike `source_counts`/`failed_sources`/
    `topics` above, which are all re-DERIVED from `body_md` on every call --
    the raw ```deltas fence this data originally came from is stripped out
    of `body_md` before it is ever stored (digest/summarize.py's
    `extract_deltas`, called inside `summarize()`), so there is nothing left
    in `body_md` for a pending resend to re-derive it from. Reading it back
    by `digest_id` instead is what makes this work identically on the
    fresh-digest path (moments after digest/main.py's `_deliver` already
    called `write_deltas` for this same `digest_id`) and a much-later
    pending resend (which never re-summarizes, so `write_deltas` is never
    called again -- see that function's own docstring for why this table is
    written exactly once per digest).

    `topics`' per-entry "key" (stable-arc-keys feature) is handled the SAME
    way `deltas` is, for the identical reason: `derive_topics(body_md)` is
    called here WITHOUT an `arc_keys` argument, since the raw ```arcs fence
    this data came from is already stripped out of `body_md` by the time it
    is stored (digest/summarize.py's `extract_arc_keys`). The persisted
    `{slug: key}` mapping (digest/state.py's `get_arc_keys`, written once by
    `write_arc_keys` right after this digest's original creation) is read
    back by `digest_id` and merged into the freshly-derived `topics` by slug
    -- this works identically on the fresh-digest and pending-resend paths,
    the same "read state back instead of re-deriving it" pattern `deltas`
    already uses.

    The merged-in "key" is only ever sent to the site when
    `cfg.arc_keys_site_enabled` is True (see that field's own docstring):
    the site's ingest validator, as of this writing, 400s the WHOLE PUT on
    an unrecognized per-entry field on `topics`, unlike its top-level
    fields' own "unknown field silently ignored" precedent -- so shipping
    "key" unconditionally would break every site publish until the site's
    own PR lands. The digest's OWN `arc_keys` table is still written
    unconditionally by digest/main.py's `_deliver` regardless of this flag,
    so flipping it on later needs no backfill -- the data is already there,
    waiting to be sent.

    `arc_contexts` (PLAN.md §11.6 "context mode") is read via
    digest/state.py's `get_unsynced_arc_contexts` -- UNLIKE `deltas`/`topics`
    just above, this is NOT scoped to `digest_id` at all: a primer describes
    an ongoing ARC, not this digest's coverage of it, so what goes out is
    whatever the site has not confirmed yet, whichever digest happens to be
    publishing. That is PLAN.md §11.6 rule 5's "send only unpublished
    primers" branch of "pick one, make it idempotent either way".

    This function owns the other half of that contract: on a publish that
    succeeds AND actually carried them, it stamps exactly those keys via
    `mark_arc_contexts_synced`, so they stop being sent. The degraded
    400-retry path above stamps NOTHING -- it publishes with
    `arc_contexts=None`, so treating its success as delivery would strand
    every primer in that payload permanently. That asymmetry is the single
    subtle thing in this function; `mark_arc_contexts_synced`'s own
    docstring carries the reasoning.

    A primer generated by today's daily run (digest/main.py's `run_daily`,
    which generates AFTER that run's own digest has already been delivered
    -- see its own docstring -- so it can never ride that SAME digest's
    publish call) therefore reaches the site on the very NEXT successful
    publish of ANY digest, and keeps riding subsequent ones until one
    lands. Site-side idempotency is real, not assumed: the Worker upserts
    `arc_context` by `key` (workers/news-site/src/ingest.js), so a
    re-delivery after a failed stamp is harmless.

    `publish_to_site`'s own truthy-only inclusion means an empty result --
    the STEADY STATE now, not just "CONTEXT_ENABLED off or nothing
    qualified yet" -- omits the field entirely, so the ordinary payload is
    byte-identical to one from before this feature existed.

    `provenance` (digest/state.py's `get_digest_provenance`) is read back by
    `digest_id`, the SAME "read stored state instead of re-deriving it"
    shape `deltas`/`topics["key"]` above already use, and for the identical
    reason: it is written once, by `create_digest`, at the moment this
    digest was originally created (digest/main.py's `_deliver`/`run_daily`/
    `run_weekly`), so a much-later pending resend has to read it back rather
    than re-derive it from `body_md` -- there is nothing in `body_md` to
    re-derive it FROM, model provenance was never part of the briefing text
    in the first place. Forwarded to `publish_to_site` unconditionally
    (`None` on a digest predating this feature, exactly like every other
    field here), which applies its own truthy-only inclusion rule.
    """
    body_html = render_body_html(body_md, allowed_urls)
    body_html_hu = (
        localize_tldr_label_hu(render_body_html(body_md_hu, allowed_urls))
        if body_md_hu is not None
        else None
    )
    source_counts = get_digest_source_counts(conn, digest_id)
    failed_sources = parse_failed_sources(body_md)
    topics = derive_topics(body_md)
    if cfg.arc_keys_site_enabled:
        arc_key_map = get_arc_keys(conn, digest_id)
        for topic in topics:
            key = arc_key_map.get(topic["slug"])
            if key:
                topic["key"] = key
    deltas = get_deltas(conn, digest_id)
    arc_contexts = get_unsynced_arc_contexts(conn)
    # Model provenance (digest/state.py's `get_digest_provenance`), the same
    # "read a stored column back by digest_id" shape `source_counts` uses
    # immediately above -- covers the fresh-digest and pending-resend paths
    # identically, since `digest/main.py`'s `_deliver`/`run_daily`/
    # `run_weekly` already persisted it into THIS digest_id's row via
    # `create_digest` before either path ever reaches here.
    provenance = get_digest_provenance(conn, digest_id)

    def _put(contexts: list[dict[str, str]] | None) -> None:
        """One PUT of this digest, with `contexts` as the `arc_contexts` field.

        A closure purely so the degraded retry below cannot drift from the
        primary call: every other one of these sixteen arguments must be
        byte-identical between the two attempts, and two hand-maintained
        copies of that call is how they would stop being.
        """
        cloud_context.guard()
        cloud_context.checkpoint(conn)
        publish_to_site(
            digest_id,
            body_md,
            body_html,
            created_at,
            item_count,
            cfg.site_publish_url,
            cfg.site_ingest_key,
            body_md_hu=body_md_hu,
            body_html_hu=body_html_hu,
            kind=kind,
            source_counts=source_counts,
            failed_sources=failed_sources,
            topics=topics,
            deltas=deltas,
            arc_contexts=contexts,
            provenance=provenance,
        )

    try:
        _put(arc_contexts)
        # Only what THIS call actually put on the wire is stampable -- see
        # `mark_arc_contexts_synced` for why "the publish succeeded" is not a
        # sufficient condition, and the degraded branch below for the case
        # that makes the distinction load-bearing.
        synced_keys = [entry["key"] for entry in arc_contexts]
    except urllib.error.HTTPError as exc:
        # Status code, not just "HTTPError". The type name alone cannot
        # distinguish an expired ingest key (401) from a payload the site's
        # validator rejected (400) from the site being down (5xx) -- three
        # failures with three completely different responses, one of which
        # (400) never clears on its own because every retry re-sends the same
        # rejected payload. Safe to log here in a way it is NOT in
        # digest/publish.py's `_send_message`: that one's URL embeds the
        # Telegram bot token, whereas this channel's `x-ingest-key`
        # authenticates via a HEADER, so neither the code nor the URL it came
        # from carries a secret. Still only the code -- no `str(exc)`, no
        # `exc.url`, no response-body read, matching that function's posture.
        if exc.code != 400 or not arc_contexts:
            logger.error("site publish failed for digest %d: HTTP %d", digest_id, exc.code)
            return False

        # A 400 with a non-empty `arc_contexts` is the one failure shape that
        # is BOTH self-inflicted and self-sustaining: the site's validator
        # rejected the payload, and the next run would re-send the identical
        # rejected payload, so "retry next run" -- the retry model every other
        # channel here relies on -- degenerates into "fail forever". That is
        # not hypothetical; it is exactly what took the site channel down on
        # 2026-08-27 (digest 249), when the stored primer count crossed the
        # site's then-12-entry MAX_ARC_CONTEXTS cap.
        #
        # `arc_contexts` is the ONLY field worth dropping to recover: it is
        # optional, it is decoration on a digest page rather than the digest
        # itself, and unlike every other optional field it is not scoped to
        # this digest at all (get_unsynced_arc_contexts -- see its docstring),
        # so it is the one field whose contents are driven by delivery
        # history rather than by this digest's own content.
        # Publishing the digest without it beats publishing nothing.
        #
        # Deliberately narrow: 400 ONLY. A 401 means the ingest key is wrong
        # and a 5xx means the site is down -- dropping a field cannot help
        # either, so a degraded retry there would just be a second doomed
        # request. And when nothing was sent in `arc_contexts` to begin with,
        # the 400 is about some OTHER field, so there is nothing to degrade.
        try:
            _put(None)
        except Exception as retry_exc:
            code = retry_exc.code if isinstance(retry_exc, urllib.error.HTTPError) else None
            logger.error(
                "site publish failed for digest %d: HTTP 400, and the retry without "
                "arc_contexts also failed: %s",
                digest_id,
                f"HTTP {code}" if code is not None else type(retry_exc).__name__,
            )
            return False

        # ERROR, not WARNING, on a request that SUCCEEDED -- deliberate. The
        # digest is published and the channel is healthy, so by severity alone
        # this is a warning. But a silent degrade is precisely how the 2026-08-27
        # outage stayed invisible while everything else logged green, and the
        # condition behind it (an app/site contract mismatch) does not heal on
        # its own and does not show up anywhere else. Availability is bought
        # here, but not with silence: this line has to be loud enough to
        # actually get looked at.
        logger.error(
            "site publish for digest %d rejected with HTTP 400; PUBLISHED WITHOUT "
            "the %d arc_contexts entries -- app/site contract mismatch, primers are "
            "NOT reaching the site until it is fixed",
            digest_id,
            len(arc_contexts),
        )
        # Nothing to stamp: the request that SUCCEEDED is the one that
        # carried no primers at all. They stay NULL and ride the next
        # healthy publish -- which is the whole reason this path can be
        # allowed to count as a publish.
        synced_keys = []
    except Exception as exc:
        logger.error("site publish failed for digest %d: %s", digest_id, type(exc).__name__)
        return False

    mark_arc_contexts_synced(conn, synced_keys)
    mark_digest_site_published(conn, digest_id)
    return True


class TelegramRunState:
    """Run-scoped Telegram circuit-breaker flag, shared by every digest one `_deliver` call handles.

    GUARD 2 of the 2026-08-06 incident (full story:
    docs/incidents/2026-08-06-telegram-flood.md): once ANY Telegram send in
    a run hits HTTP 429, every remaining Telegram send for the REST OF THAT
    RUN must be skipped -- across both the pending-digests retry loop and
    the freshly-summarized digest in the same `_deliver` call, not just the
    rest of whichever loop iteration tripped it. That requires state that
    outlives a single `_deliver_telegram` call and is visible to every
    later one in the same run, without resorting to
    a module-level global (which would leak across runs/tests and isn't
    thread/asyncio-reentrancy-safe). A single instance, created fresh at the
    top of a run mode in main.py (`_deliver` or `run_daily`) and threaded
    down through `deliver_channels` (directly, or via `deliver_pending`)
    into `_deliver_telegram`, gives exactly that lifetime with none of a
    global's downsides. Deliberately a plain mutable object (not a frozen
    dataclass, not a bool return-value threaded back up): every call site
    needs to both read and write the SAME flag, and passing a bool by value
    around a loop would lose the mutation the moment it happened inside one
    `_deliver_telegram` call.
    """

    def __init__(self) -> None:
        self.rate_limited = False


def _telegram_thread_id_for_kind(cfg: Config, kind: str) -> int:
    """Pick the Telegram forum-topic thread id for a digest's `kind`.

    A "daily" digest goes to `cfg.telegram_daily_thread_id` when the owner
    configured one -- a separate topic so daily briefs don't interleave with
    the window digests' own TL;DR topic. A "weekly" digest goes to
    `cfg.telegram_weekly_thread_id` the same way, one editorial rung up, so
    the weekly brief doesn't interleave with either the window or daily
    topic. When the relevant per-kind thread id is unset (`None`, the
    default), this falls back to `cfg.telegram_notify_thread_id` -- the same
    topic every digest used before the daily-brief feature existed -- and
    logs an INFO line noting the fallback, since a single-topic deployment
    is a valid, unremarkable configuration, not a misconfiguration worth a
    WARNING or ConfigError. A "positions" digest follows the identical
    pattern via `cfg.telegram_positions_thread_id` -- the owner's dedicated
    tracker topic. Every other `kind` (currently only "window") always uses
    `cfg.telegram_notify_thread_id` unconditionally.
    """
    if kind == "patreon":
        if cfg.telegram_patreon_thread_id is not None:
            return cfg.telegram_patreon_thread_id
        logger.info(
            "TELEGRAM_PATREON_THREAD_ID unset, falling back to the window digest's "
            "telegram thread for this patreon post"
        )
    elif kind == "daily":
        if cfg.telegram_daily_thread_id is not None:
            return cfg.telegram_daily_thread_id
        logger.info(
            "TELEGRAM_DAILY_THREAD_ID unset, falling back to the window digest's "
            "telegram thread for this daily brief"
        )
    elif kind == "weekly":
        if cfg.telegram_weekly_thread_id is not None:
            return cfg.telegram_weekly_thread_id
        logger.info(
            "TELEGRAM_WEEKLY_THREAD_ID unset, falling back to the window digest's "
            "telegram thread for this weekly brief"
        )
    elif kind == "positions":
        if cfg.telegram_positions_thread_id is not None:
            return cfg.telegram_positions_thread_id
        logger.info(
            "TELEGRAM_POSITIONS_THREAD_ID unset, falling back to the window digest's "
            "telegram thread for this positions update"
        )
    return cfg.telegram_notify_thread_id


def _deliver_telegram(
    conn: sqlite3.Connection,
    cfg: Config,
    digest_id: int,
    body_md: str,
    created_at: str,
    telegram_state: TelegramRunState,
    kind: str = "window",
) -> bool:
    """Send the Telegram TL;DR channel for one digest. Returns True on success.

    Two guards run BEFORE any network call is attempted, both added after
    the 2026-08-06 flood incident (full story:
    docs/incidents/2026-08-06-telegram-flood.md):

    GUARD 1 -- freshness window: if `created_at` is older than
    `_TELEGRAM_MAX_AGE`, this digest is never sent to Telegram at all. It is
    instead marked `telegram_sent` directly (skipping `send_telegram_tldr`
    entirely) and this function returns True -- a stale digest silently
    "catching up" is exactly the failure mode this guard exists to prevent,
    so the channel is treated as successfully done, not failed, once this
    decision is made. `created_at` is parsed the same way
    digest/summarize.py's `_format_digest_age` does (including its
    naive-timestamp-treated-as-UTC fallback), since every `created_at` this
    codebase writes is the identical `datetime.now(UTC).isoformat()` shape
    (state.py's `create_digest`).

    GUARD 2 -- per-run 429 circuit breaker: if `telegram_state.rate_limited`
    is already set (an EARLIER digest in this same run hit a 429), this
    digest's send is skipped without even attempting it, and this function
    returns False -- unlike GUARD 1, this is a real failure: the digest
    still needs to go out, just not this run, so the caller's overall result
    must reflect that (the incident's non-zero exit / OnFailure alert must
    still fire). If THIS digest's own send is the one that comes back with a
    429 (`TelegramSendError.status == 429`), `telegram_state.rate_limited` is
    flipped here so every LATER digest in this run also skips, and a single
    WARNING is logged at the moment the breaker trips -- never once per
    skipped digest afterward, since this branch is unreachable once the flag
    is already set (see the early-return above).

    On any other failure the digest row is left `telegram_sent = 0`, retried
    by a later run's `get_pending_digests` pass exactly like the other two
    channels. `send_telegram_tldr` already guarantees its own raised message
    (and any log line it emits) never includes the response body or the
    bot-token-bearing request URL -- this function additionally only logs
    the exception's TYPE NAME, never `str(exc)`, as one more layer against
    that secret ever reaching a log line.

    `kind` ("window", "daily", or "weekly", default "window") selects which forum
    topic this send targets, via `_telegram_thread_id_for_kind` -- see that
    function's docstring. The caller always passes the digest's own actual
    stored kind, on both the fresh-digest and pending-resend paths (the
    latter is exactly why `get_pending_digests`/`digest_meta` had to start
    exposing `kind` at all: a pending "daily" row retried in a LATER run
    must still land in the daily topic, not silently fall back to "window"'s
    default here).
    """
    created = datetime.fromisoformat(created_at)
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if datetime.now(UTC) - created > _TELEGRAM_MAX_AGE:
        logger.info(
            "digest %d too old for telegram announcement, marking sent without notifying",
            digest_id,
        )
        mark_digest_telegram_sent(conn, digest_id)
        return True

    if telegram_state.rate_limited:
        return False

    if not _begin_cloud_send(conn, digest_id, "telegram"):
        return False
    try:
        if kind == "patreon":
            # A different message shape entirely, not a parameterization --
            # see publish.send_telegram_post. Both buttons point OFF-site
            # (the post, and its embedded video when it has one), so
            # site_public_base has no role here.
            post_url, embed_url = get_digest_post_link(conn, digest_id)
            send_telegram_post(
                body_md,
                created_at,
                post_url,
                embed_url,
                cfg.telegram_notify_bot_token,
                cfg.telegram_notify_chat_id,
                _telegram_thread_id_for_kind(cfg, kind),
            )
        elif kind == "positions":
            # No site page exists for this kind (it is hidden -- publishing
            # the owner's portfolio tracker is the one thing this feature
            # must not do), so the TL;DR-plus-site-button shape below would
            # ship a button to a 404. The whole body goes to the topic
            # instead; see publish.send_telegram_tracker.
            send_telegram_tracker(
                body_md,
                created_at,
                cfg.telegram_notify_bot_token,
                cfg.telegram_notify_chat_id,
                _telegram_thread_id_for_kind(cfg, kind),
            )
        else:
            send_telegram_tldr(
                digest_id,
                body_md,
                created_at,
                cfg.telegram_notify_bot_token,
                cfg.telegram_notify_chat_id,
                _telegram_thread_id_for_kind(cfg, kind),
                cfg.site_public_base,
            )
    except TelegramPartialSend as exc:
        if cloud_context.active():
            _cloud_send_outcome(conn, digest_id, "telegram", "uncertain")
            telegram_state.rate_limited = exc.status == 429
            logger.error("cloud delivery uncertain: digest=%d channel=telegram partial", digest_id)
            return False
        # Part 1 (at least) is already in the topic. Retrying would re-send
        # it, so mark the digest done -- then still return False, so the run
        # exits non-zero and OnFailure alerts a human to the gap.
        #
        # The breaker check mirrors the TelegramSendError branch below: a
        # 429 mid-chain is the same "stop sending this run" signal as a 429
        # on a whole message, and without this every later post in the run
        # would keep firing into an already-rate-limited API.
        if exc.status == 429:
            telegram_state.rate_limited = True
            logger.warning(
                "telegram rate limited (429) mid-chain; skipping remaining telegram sends this run"
            )
        logger.error(
            "digest %d only partially sent (%d/%d parts); marking sent to "
            "avoid duplicating the delivered parts on retry",
            digest_id,
            exc.parts_sent,
            exc.parts_total,
        )
        mark_digest_telegram_sent(conn, digest_id)
        return False
    except LookupError:
        _cloud_send_outcome(conn, digest_id, "telegram", "pending")
        # A patreon digest with no linked item cannot produce a button, and
        # a post message whose button points nowhere is worse than a retry.
        # Left telegram_sent = 0 so a later run picks it up, exactly like
        # any other non-429 failure below.
        logger.error("patreon digest %d has no item to link to; not sending", digest_id)
        return False
    except TelegramSendError as exc:
        _cloud_send_outcome(
            conn, digest_id, "telegram",
            "pending" if exc.status is not None and 400 <= exc.status < 500 else "uncertain",
        )
        if exc.status == 429:
            telegram_state.rate_limited = True
            logger.warning(
                "telegram rate limited (429); skipping remaining telegram sends this run"
            )
        logger.error("telegram notify failed for digest %d: %s", digest_id, type(exc).__name__)
        return False
    except Exception as exc:
        _cloud_send_outcome(conn, digest_id, "telegram", "uncertain")
        logger.error("telegram notify failed for digest %d: %s", digest_id, type(exc).__name__)
        return False

    mark_digest_telegram_sent(conn, digest_id)
    _cloud_send_outcome(conn, digest_id, "telegram", "confirmed")
    return True


def deliver_channels(
    conn: sqlite3.Connection,
    cfg: Config,
    digest_id: int,
    body_md: str,
    item_count: int,
    created_at: str,
    done: dict[str, bool],
    telegram_state: TelegramRunState,
    body_md_hu: str | None = None,
    kind: str = "window",
    extra_allowed_urls: Collection[str] = (),
    hidden: frozenset[str] = frozenset(),
) -> bool:
    """Attempt every ENABLED, not-yet-done channel for one digest, independently.

    `extra_allowed_urls` (PLAN.md §11.4) widens the `kind == "daily"`
    allowlist beyond what `get_daily_allowed_urls` alone re-derives from the
    DB -- see that branch below for the full rationale. Defaults to `()`, a
    no-op for every OTHER call site (window/weekly digests, and the
    pending-resend path via `deliver_pending`, which has no verification
    session's widened set to thread through and simply omits this
    argument): a caller that doesn't pass it gets byte-identical behavior to
    before this parameter existed.

    `body_md_hu`, when not None, is passed straight through to
    `_deliver_site` -- the only channel that carries a Hungarian field (see
    that function's docstring). Email and Telegram are unaffected: email
    only ever sends the English body, and Telegram's message is a short
    TL;DR pointer to the site page, not a full body -- there is no Hungarian
    variant of either.

    `telegram_state` is purely passed through to `_deliver_telegram` -- see
    `TelegramRunState`'s docstring for why it has to be the SAME instance
    across every digest `_deliver` handles in one run, not a fresh one per
    call here.

    `done` is the digest's current per-channel completion state (from
    `get_pending_digests`, or `{"email": False, "site": False, "telegram":
    False}` for a brand-new digest -- see `_deliver`). A channel that is
    DISABLED (per `cfg`) or already `done` is skipped entirely: it is never
    attempted, never logged as a failure, and never counted against this
    digest's overall success.

    Each attempted channel gets its own try/except (`_deliver_email`/
    `_deliver_site`/`_deliver_telegram`) and, on success, marks its OWN flag
    immediately via its own `mark_digest_*` call -- each of which is its own
    tiny commit (see digest/state.py). This is what makes the three channels
    independent: email failing can never roll back a site publish that
    already succeeded moments earlier in this same call, because that
    success was already durably committed before email was even attempted.
    A failure only logs (exception type name only, never a message that
    could carry credentials or a bot-token-bearing URL) and this function
    moves on to the next channel.

    Ordering: site is attempted BEFORE Telegram. This is a real dependency,
    not an arbitrary choice -- the Telegram message links to the site's own
    page for this digest (`f"{public_base}/d/{digest_id}"`,
    digest/publish.py's `send_telegram_tldr`). If the site channel is
    ENABLED for this run and still NOT done after its own attempt above
    (either it just failed, or it was already pending from an earlier run
    and this call didn't even reach it because it's disabled -- see below),
    Telegram is skipped for this digest THIS RUN rather than sending a link
    to a page that doesn't exist yet; it will be retried automatically next
    run once site publish succeeds. This skip does NOT apply when the site
    channel is disabled entirely (`cfg.site_publish_url` unset) -- an
    intentionally site-less deployment must not have Telegram permanently
    blocked by a channel it never intended to use.

    Returns True iff every ENABLED channel for this digest is done (already
    was, or just succeeded) by the time this returns -- a disabled channel
    trivially counts as "done" for this purpose, since there is nothing left
    for it to accomplish.

    `kind` ("window", "daily", or "weekly", default "window") is passed straight
    through to `_deliver_site` (the site's `kind` payload field) and
    `_deliver_telegram` (which forum topic to send to) -- neither channel's
    ENABLED-ness, done-ness, or ordering logic above depends on it at all;
    it only changes what those two channels DO once they're already decided
    to run.
    """
    email_enabled = cfg.email_enabled
    site_enabled = cfg.site_publish_url is not None
    telegram_enabled = cfg.telegram_notify_bot_token is not None

    email_done = done["email"] or not email_enabled
    site_done = done["site"] or not site_enabled
    telegram_done = done["telegram"] or not telegram_enabled

    # Per-channel status for the digest_delivery log line at the bottom of
    # this function -- seeded from the same enabled/entry-done facts as the
    # *_done variables above, then overwritten below only inside the branch
    # that actually attempts (or explicitly skips) that channel this call.
    email_status = "disabled" if not email_enabled else "done" if email_done else None
    site_status = "disabled" if not site_enabled else "done" if site_done else None
    telegram_status = "disabled" if not telegram_enabled else "done" if telegram_done else None

    # `hidden` channels: this digest is produced and stored, but deliberately
    # never shown on these channels (see `_parse_hidden_channels` in
    # digest/main.py for which runs use it and why).
    #
    # Marking the DB flag is NOT optional bookkeeping, it is the whole
    # mechanism. `get_pending_digests` treats any enabled channel whose flag
    # is 0 as an incomplete delivery, so a merely-skipped channel would be
    # picked up by the NEXT run's `deliver_pending` and shown then -- turning
    # "hidden" into "delivered late", which is worse than not hiding it at
    # all. The flag has to say resolved.
    #
    # That does mean the stored flag reads "done" for something that was
    # never transmitted -- the flags are two-state and there is no
    # `*_suppressed` column to say otherwise (adding one is a schema
    # migration for a distinction only this log line cares about). The
    # digest_delivery line below therefore reports "hidden" rather than
    # "sent", so the operational record stays honest even though the column
    # cannot.
    for channel, enabled in (
        ("email", email_enabled),
        ("site", site_enabled),
        ("telegram", telegram_enabled),
    ):
        if channel not in hidden or not enabled or done[channel]:
            continue
        _MARK_CHANNEL_DONE[channel](conn, digest_id)
        if channel == "email":
            email_done, email_status = True, "hidden"
        elif channel == "site":
            site_done, site_status = True, "hidden"
        else:
            telegram_done, telegram_status = True, "hidden"

    # A "daily" digest stamps NO items of its own (it consumes a day's worth
    # of window digests, never raw items -- see state.py's create_digest
    # `kind` docstring), so get_digest_item_urls against it always returns
    # the empty set -- deriving the allowlist that way here unconditionally
    # used to defang EVERY citation link on a daily brief, on every channel
    # (the bug get_daily_allowed_urls exists to fix; see its docstring). A
    # "weekly" digest has the identical problem, one rung further up (it
    # stamps no items either, and neither does the daily row it would
    # otherwise fall back to) -- get_weekly_allowed_urls fixes it the same
    # way, re-deriving the transitive allowlist from the WINDOW digests two
    # hops down (see its own docstring). Both email and site still receive
    # the SAME set either way -- they must render identical content, see
    # this function's own docstring.
    if kind == "daily":
        # PLAN.md §11.4: when the daily brief went through the verify pass,
        # its citations can also include URLs the verifier itself fetched
        # (plus their normalize_url/trailing-slash variants -- see
        # digest/verify.py's `widen_allowed_urls`), which get_daily_
        # allowed_urls alone has no way to know about -- it only re-derives
        # the DB-backed allowlist (the source window digests' own stamped
        # item URLs). Without this union, a citation `verify_daily` already
        # enforced successfully during summarization would get stripped a
        # SECOND time right here, at render time, defeating verification
        # even within the SAME run that produced it. `extra_allowed_urls`
        # defaults to `()`, so every other call (window/weekly digests, and
        # a pending-resend retry of an old verified daily brief -- which has
        # no live verification session's widened set to thread through) is
        # a no-op union with the DB-derived set, unchanged from before this
        # parameter existed. A resend's own narrow caveat: if channel
        # delivery is only partially done during the SAME run that produced
        # a verified brief (the fresh path just below still has
        # extra_allowed_urls), a LATER run's pending-resend pass has no way
        # to recover this run's widened set (it isn't persisted anywhere) --
        # its own verifier-only citations degrade to plain text on that
        # later retry, same non-crashing, narrow-blast-radius shape as the
        # boundary-sliver caveat get_daily_allowed_urls' own docstring
        # already documents.
        allowed_urls = get_daily_allowed_urls(conn, created_at) | set(extra_allowed_urls)
    elif kind == "weekly":
        allowed_urls = get_weekly_allowed_urls(conn, created_at)
    else:
        allowed_urls = get_digest_item_urls(conn, digest_id)

    if email_enabled and not email_done:
        email_done = _deliver_email(conn, cfg, digest_id, body_md, item_count, allowed_urls)
        email_status = "sent" if email_done else "failed"

    if site_enabled and not site_done:
        site_done = _deliver_site(
            conn,
            cfg,
            digest_id,
            body_md,
            item_count,
            created_at,
            allowed_urls,
            body_md_hu,
            kind=kind,
        )
        site_status = "sent" if site_done else "failed"

    if telegram_enabled and not telegram_done:
        if site_enabled and not site_done:
            logger.info("digest %d: skipping telegram this run, site publish not done", digest_id)
            telegram_status = "skipped"
        else:
            telegram_done = _deliver_telegram(
                conn, cfg, digest_id, body_md, created_at, telegram_state, kind=kind
            )
            telegram_status = "sent" if telegram_done else "failed"

    # Loki-queryable per-channel outcome for this one digest -- the
    # human-readable per-failure logs above (_deliver_email/_deliver_site/
    # _deliver_telegram) stay as they are; this line is what lets a Loki
    # query answer "what happened to each channel of digest N" (or "which
    # channel kind keeps failing") without a log dive across those separate
    # lines.
    logger.info(
        "digest_delivery %s",
        json.dumps(
            {
                "digest_id": digest_id,
                "kind": kind,
                "email": email_status,
                "site": site_status,
                "telegram": telegram_status,
            },
            sort_keys=True,
        ),
    )

    return email_done and site_done and telegram_done


def deliver_pending(
    conn: sqlite3.Connection, cfg: Config, telegram_state: TelegramRunState
) -> bool:
    """Retry channel delivery for every pending digest (any kind), oldest first.

    Shared by `_deliver` (the 6-hourly run's own pending-resend pass) and
    `run_daily` (so a daily brief left partially delivered by a previous
    day's run gets retried before today's new brief is even summarized) --
    extracted specifically so this retry logic has exactly one
    implementation, rather than the window and daily run modes silently
    drifting apart on how a pending digest gets retried.

    `telegram_state` is the caller's OWN `TelegramRunState` instance (see
    its docstring) -- shared across both this pending pass and whatever
    fresh digest the caller summarizes afterward in the SAME run, so a 429
    hit retrying an old digest here also stops that later fresh send, and
    vice versa.

    Does not filter on digest `kind`: `get_pending_digests` returns every
    digest (window or daily) with at least one ENABLED channel still
    undelivered, and a pending "daily" row is exactly as valid a retry
    candidate as a pending "window" one. The digest's own stored `kind`
    (now returned by `get_pending_digests` alongside everything else -- see
    its docstring) is threaded into `deliver_channels` so the retry picks
    the right Telegram thread (window vs daily topic -- see
    `_telegram_thread_id_for_kind`) instead of silently defaulting to
    "window".

    Returns True iff every enabled channel of every pending digest is done
    (already was, or just succeeded) by the time this returns -- mirrors
    `deliver_channels`'s own per-digest contract, ANDed across every
    pending digest. A failure retrying one pending digest does NOT
    short-circuit the rest: channels (and digests) are independent by
    design, so a broken SMTP path must not stop a healthy site/Telegram
    channel from delivering a DIFFERENT pending digest.
    """
    email_enabled = cfg.email_enabled
    site_enabled = cfg.site_publish_url is not None
    telegram_enabled = cfg.telegram_notify_bot_token is not None

    all_ok = True
    pending = get_pending_digests(conn, email_enabled, site_enabled, telegram_enabled)
    for digest_id, body_md, done, kind in pending:
        logger.info("retrying delivery of digest %d (kind=%s)", digest_id, kind)
        item_count, created_at, body_md_hu, _kind = digest_meta(conn, digest_id)
        ok = deliver_channels(
            conn,
            cfg,
            digest_id,
            body_md,
            item_count,
            created_at,
            done,
            telegram_state,
            body_md_hu,
            kind=kind,
        )
        all_ok = all_ok and ok
    return all_ok


def publish_connector_pending(conn: sqlite3.Connection, cfg: Config, kind: str) -> bool:
    """PUT every connector-pending post of lane `kind` to the Worker; True iff all succeeded.

    Drains ALL rows still flagged for the lane, so it is both the fresh publish
    of this run's post and the retry of earlier failures -- call it on every
    run of the lane, including quiet ones. A lane not in `cfg.connector_lanes`
    is an immediate True. Failures log the digest id, lane and exception TYPE
    only (never `str(exc)`), leave the flag set and never raise: this pass
    must not disturb the lane's own Telegram delivery.
    """
    if kind not in cfg.connector_lanes:
        return True
    assert cfg.site_publish_url is not None and cfg.site_ingest_key is not None
    all_ok = True
    for digest_id, body_md, created_at, item_count in get_connector_pending_digests(conn, kind):
        try:
            source_url: str | None = None
            if kind == "patreon":
                try:
                    source_url = get_digest_post_link(conn, digest_id)[0]
                except LookupError:
                    source_url = None
            cloud_context.guard()
            cloud_context.checkpoint(conn)
            publish_lane_post(
                digest_id,
                kind,
                body_md,
                created_at,
                item_count,
                cfg.site_publish_url,
                cfg.site_ingest_key,
                source_url=source_url,
            )
            clear_digest_connector_pending(conn, digest_id)
        except Exception as exc:
            logger.error(
                "connector publish of digest %d (lane=%s) failed: %s",
                digest_id,
                kind,
                type(exc).__name__,
            )
            all_ok = False
        else:
            logger.info("connector publish of digest %d (lane=%s) done", digest_id, kind)
    return all_ok
