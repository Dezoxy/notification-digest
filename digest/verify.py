"""PLAN.md §11.4 -- the optional verified-briefing pass over the daily brief.

A sibling of digest/daily.py and digest/translate.py, kept as its own module
rather than folded into digest/summarize.py: this is the ONLY code path in
the whole pipeline that invokes `codex exec` with a tool enabled (live web
search; see run_codex_verify's docstring for the security posture), it
returns the pages the model opened alongside its text, and it has a dedicated
failure type (VerificationUnavailable) that its caller soft-fails on.

It still reuses digest/summarize.py's `validate_output`, `enforce_link_
allowlist`, `strip_tldr_citations`, and `renumber_citations` rather than
reimplementing any of them: the verified brief is still "briefing markdown
that must have a real `## ` heading" and "a markdown document whose links
must be checked for provenance", exactly the same two contracts every other
briefing in this codebase has to satisfy.
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from digest.codex_cli import CodexError, run_exec
from digest.config import codex_subprocess_env
from digest.summarize import (
    SummarizeError,
    enforce_link_allowlist,
    renumber_citations,
    strip_tldr_citations,
    validate_output,
)

logger = logging.getLogger(__name__)

_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "verify-daily.md"
_BUDAPEST_TZ = ZoneInfo("Europe/Budapest")
VerificationFallback = Callable[[str, str, int, str], tuple[str, list[str]]]


class VerificationUnavailable(Exception):
    """Raised when the verification pass could not produce a trustworthy result.

    Covers every failure of the `codex exec` call itself: a non-zero exit, a
    timeout, a failed turn or an empty answer. The caller (digest/main.py's
    `run_daily`) does not need to distinguish WHY verification failed --
    PLAN.md §11.4's contract is "unverified-on-time beats no brief", so every
    one of them routes to the identical soft-fail: ship the draft, prepend the
    code-generated "⚠ verification unavailable this run" banner, keep going.
    Messages must never include the verify prompt's own text or the CLI's raw
    output, mirroring digest/summarize.py's `SummarizeError` -- the prompt
    embeds the day's own briefing content, and the output could embed fetched
    web content too.
    """


def run_codex_verify(
    prompt: str,
    model: str,
    timeout_seconds: int,
    effort: str,
    fallback: VerificationFallback | None = None,
) -> tuple[str, list[str]]:
    """Run the verify prompt through `codex exec` with live web search.

    Returns `(text, visited_urls)`. This is the one call in this codebase that
    enables a tool. Everything else stays locked down exactly as for a toolless
    call (digest/codex_cli.py's `run_exec`): no shell, no file access, a
    scrubbed environment and a neutral working directory. The web tool is the
    provider's hosted search. It ran in testing with the sandbox's own network
    access off, so a fetched page's prompt injection has nothing on this
    machine to act on.

    `visited_urls` is PLAN.md §11.4's Wall 2: "the allowlist widens ONLY with
    URLs the verifier provably fetched, extracted deterministically from the
    CLI transcript, never from model prose." They come from the CLI's
    structured `web_search` events whose action is `open_page`
    (digest/codex_cli.py's `parse_events`), deduplicated in first-seen order.
    A search lists candidate links the model has SEEN, not pages it has READ,
    so search results are excluded on purpose; prompts/verify-daily.md tells
    the model the same rule this enforces mechanically. Small differences
    between an opened URL and how the model cites it (tracking params, a
    trailing slash) are absorbed by `widen_allowed_urls`, not guessed here.

    The event shape is observed behaviour of codex-cli 0.172.0, not a
    documented contract. If it drifts, events are skipped and `visited_urls`
    shrinks: a citation then loses its link downstream
    (`enforce_link_allowlist`). An unopened URL can never get through.

    Raises `VerificationUnavailable` -- never `SummarizeError` -- on any
    failure of the call. "The model found nothing to verify" is not a failure:
    it is an empty `visited_urls` with non-empty `text`.
    When supplied, the API fallback is tried after confirmed subscription
    allowance exhaustion and must supply the same text and URL provenance.
    """
    try:
        result = run_exec(
            prompt, model, timeout_seconds, effort, codex_subprocess_env(), web_search=True
        )
    except CodexError as exc:
        if exc.allowance_exhausted and fallback is not None:
            try:
                return fallback(prompt, model, timeout_seconds, effort)
            except SummarizeError:
                raise VerificationUnavailable("verification API fallback failed") from None
        raise VerificationUnavailable(str(exc)) from None
    return result.text, list(result.opened_urls)


# Tracking query-parameter names normalize_url strips outright, per PLAN.md
# §11.4's locked-down rule set ("nothing else"). `utm_*` is a prefix (utm_
# source/medium/campaign/term/content, and any future utm_ variant);
# fbclid/gclid/ref_src are exact param names (Facebook/Google click-id
# trackers, and X's own referral-source tag).
_TRACKING_PARAM_EXACT = {"fbclid", "gclid", "ref_src"}


def normalize_url(url: str) -> str:
    """Pure, idempotent URL normalization for allowlist-widening comparisons only.

    PLAN.md §11.4's locked URL-normalization rule, implemented EXACTLY and
    ONLY as specified -- "nothing else":

    1. Lowercase the scheme and host (URI schemes/hosts are case-
       insensitive per RFC 3986; `HTTPS://Example.COM/x` and
       `https://example.com/x` are the same resource).
    2. Strip a default port (`:80` on `http`, `:443` on `https`) -- an
       explicit default port and no port at all address the same resource.
    3. Strip the fragment (`#section`) -- never sent to the server, never
       part of what was fetched.
    4. Strip tracking query params (`utm_*`, `fbclid`, `gclid`, `ref_src`)
       -- present or absent, they never change which resource a URL
       identifies.
    5. Collapse a trailing slash on a NON-root path (`/a/` -> `/a`;
       `/` stays `/`) -- a bare-origin URL's root path is left untouched,
       since stripping it there would change `scheme://host/` into
       `scheme://host`, which is a different (if equivalent-looking)
       string this function's contract does not claim to also normalize
       (that direction -- adding/removing a trailing slash regardless of
       depth -- is `widen_allowed_urls`'s separate "trailing-slash variant"
       step, not this function's job).

    Everything else survives untouched: query param VALUES, query param
    ORDER (besides removing the tracking ones), path case, userinfo. This
    is a narrow, auditable rule set for allowlist-widening comparisons, not
    a general-purpose URL canonicalizer -- widening the rule set later
    needs a deliberate PLAN.md decision, not a silent expansion here.

    Idempotent by construction: every rule above, reapplied to its own
    already-normalized output, is a no-op (an already-lowercase string
    lowercases to itself, an already-stripped default port has no port left
    to strip, etc.) -- `normalize_url(normalize_url(x)) == normalize_url(x)`
    holds for every input, not just well-formed ones (tested).
    """
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    default_port = {"http": 80, "https": 443}.get(scheme)

    netloc = hostname
    if parsed.username:
        userinfo = parsed.username
        if parsed.password:
            userinfo = f"{userinfo}:{parsed.password}"
        netloc = f"{userinfo}@{netloc}"
    if parsed.port is not None and parsed.port != default_port:
        netloc = f"{netloc}:{parsed.port}"

    kept_params = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAM_EXACT
    ]
    query = urllib.parse.urlencode(kept_params)

    path = parsed.path
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/") or "/"

    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def _toggle_trailing_slash(url: str) -> str:
    """Return the OPPOSITE-trailing-slash form of `url`: add one if absent, strip one if present.

    Private to this module -- used only by `widen_allowed_urls`, never
    exported as part of `normalize_url`'s own contract (that function only
    ever COLLAPSES a trailing slash on a non-root path; it never adds one).
    A verifier citing `https://example.com/report` when the pipeline
    fetched `https://example.com/report/` (or vice versa) is a real,
    expected mismatch shape `normalize_url` alone does not close -- that
    function strips a trailing slash from a NON-root path, but a URL with
    NO trailing slash at all is already "normalized" by that rule and never
    gains one. This function exists specifically to add the missing
    direction: the widened allowlist needs BOTH the as-fetched form and its
    slash-toggled sibling, since `enforce_link_allowlist`/
    `_enforce_anchor_provenance` are both exact-string-membership checks
    with no normalization of their own.

    Guards against mangling a bare `scheme://` with no host/path at all
    (not a URL shape this codebase's collectors or the web tool ever
    produce, but cheap to guard defensively rather than assume).
    """
    if url.endswith("/") and len(url) > 1 and not url.endswith("://"):
        return url[:-1]
    return url + "/"


def widen_allowed_urls(existing_urls: Collection[str], visited_urls: Collection[str]) -> set[str]:
    """Build the widened link-provenance allowlist, per PLAN.md §11.4's locked formula.

    widened = existing_urls (verbatim, UNTOUCHED)
            ∪ visited_urls (as-is)
            ∪ {normalize_url(u) for u in visited_urls}
            ∪ {trailing-slash-toggled(u) for u in visited_urls}

    `existing_urls` -- the draft's own allowlist (the union of the source
    window digests' stamped item URLs, unchanged from what `summarize_daily`
    was already checked against) -- is deliberately NEVER normalized here:
    those URLs are already the ground truth this pipeline has always
    enforced, and running them through `normalize_url` could theoretically
    ADD a normalized form that happens to collide with something that
    should NOT be allowed (astronomically unlikely, but there is no reason
    to take on that risk for URLs that were already exactly right).
    `visited_urls` gets three forms specifically because those are new,
    freshly-fetched URLs the verifier's own citations have to match
    byte-for-byte against, and a citation can plausibly diverge from the
    as-fetched URL in either of two independent ways (tracking-param/case/
    port noise, or a trailing-slash toggle) -- covering both, plus the raw
    as-fetched form itself, is what makes `enforce_link_allowlist`'s
    exact-membership check tolerant of the mismatches PLAN.md §11.4
    anticipated without weakening what it rejects: a citation to a URL the
    pipeline never fetched at all still has no path into this set.

    Passed straight to the EXISTING, UNCHANGED enforcement functions
    (`enforce_link_allowlist`, `digest/emailer.py`'s
    `_enforce_anchor_provenance`) -- this function only builds the set they
    check against; it enforces nothing itself.
    """
    widened = set(existing_urls)
    for url in visited_urls:
        widened.add(url)
        widened.add(normalize_url(url))
        widened.add(_toggle_trailing_slash(url))
    return widened


def build_verify_prompt(draft_body_md: str, max_web_ops: int, now: datetime) -> str:
    """Load prompts/verify-daily.md and substitute its MAX_WEB_OPS/TODAY_LABEL/DRAFT_MD.

    `draft_body_md` is today's daily brief draft (digest/daily.py's
    `summarize_daily` output) -- this codebase's OWN prior output, but
    derived from the same untrusted, scraped Telegram/X/news material as
    everything else in this pipeline, so it gets the IDENTICAL fencing
    discipline `digest/daily.py`'s `build_daily_prompt` and
    `digest/translate.py`'s `build_translate_prompt` both apply to their own
    body_md-shaped inputs: every backtick escaped to its JSON unicode-escape
    form (`` ` `` -> `\\u0060`, reversed on the model's OUTPUT by
    `verify_daily` before anything else touches it, mirroring those two
    functions' own callers) and every "{{" neutralized into "{ {" via the
    same lookahead-based substitution, so a run of 3+ braces can't leave a
    live placeholder-shaped pair behind. See `build_daily_prompt`'s own
    docstring for the full "why fencing discipline applies even to our own
    prior output" reasoning; it is not repeated a second time here.

    `max_web_ops`/`now` are both code-generated, deterministic values with
    no untrusted content in them -- substituted in ANY order relative to
    each other, but both strictly BEFORE `{{DRAFT_MD}}`, identical ordering
    discipline to every other prompt-builder in this codebase
    (`digest/summarize.py`'s `build_prompt`, `digest/daily.py`'s
    `build_daily_prompt`): str.replace rescans its whole input on every
    call, so the untrusted-derived substitution must always go last, or a
    draft that happened to contain the literal text "{{MAX_WEB_OPS}}" could
    get rewritten by a later .replace() call.

    `now` renders as a bare Europe/Budapest date (`{{TODAY_LABEL}}`, e.g.
    "2026-08-10") -- search recency grounding only ("what does 'today'
    mean when you search"), not a full timestamp; the verify pass has no
    "evening brief" framing of its own the way `build_daily_prompt`'s
    `{{NOW_LABEL}}` does; that framing belongs to the draft it is checking,
    not to this pass.
    """
    template = _PROMPT_PATH.read_text()
    today_label = f"{now.astimezone(_BUDAPEST_TZ):%Y-%m-%d}"
    escaped_draft = draft_body_md.replace("`", "\\u0060")
    escaped_draft = re.sub(r"\{(?=\{)", "{ ", escaped_draft)
    return (
        template.replace("{{MAX_WEB_OPS}}", str(max_web_ops))
        .replace("{{TODAY_LABEL}}", today_label)
        .replace("{{DRAFT_MD}}", escaped_draft)
    )


def verify_daily(
    draft_body_md: str,
    allowed_urls: Collection[str],
    model: str,
    timeout_seconds: int,
    effort: str,
    max_web_ops: int,
    *,
    now: datetime | None = None,
    fallback: VerificationFallback | None = None,
) -> tuple[str, set[str]]:
    """Run the verification pass over an already-validated daily draft.

    Pipeline mirrors `digest/daily.py`'s `summarize_daily` and
    `digest/translate.py`'s `translate_digest`: build the prompt
    (`build_verify_prompt`), run it (`run_codex_verify`, this module's own
    tool-enabled CLI call), validate the structural contract
    (`validate_output`, reused unchanged from `digest/summarize.py` -- at
    least one real `## ` heading, exactly the same bar every other briefing
    in this codebase has to clear), reverse the backtick escape
    `build_verify_prompt` applied to the draft (mirroring
    `summarize_daily`'s own identical reversal), widen the allowlist
    (`widen_allowed_urls`), enforce it (`enforce_link_allowlist`, reused
    UNCHANGED -- this function only ever WIDENS what set gets passed in,
    never touches the enforcement logic itself), then
    `strip_tldr_citations`/`renumber_citations` last, identical ordering to
    `summarize_daily` and for the identical reason (the owner's requirement
    that the TL;DR paragraph carry no citation links applies to every
    briefing this codebase produces, and renumbering only rewrites link
    TEXT, never a URL, so it cannot affect the provenance guarantee link
    enforcement just established).

    Returns `(verified_body_md, widened_allowed_urls)` -- the caller
    (digest/main.py's `run_daily`) needs the widened set too, to thread it
    into `deliver_channels` so the SAME widened allowlist is used at
    render/delivery time, not just during this function's own
    `enforce_link_allowlist` pass (see `digest/deliver.py`'s
    `deliver_channels` `extra_allowed_urls` parameter).

    Raises `VerificationUnavailable` (from `run_codex_verify`, covering
    every CLI/transcript failure shape) or `SummarizeError` (from
    `validate_output`, covering "the model's output failed the daily
    contract") -- this function does NOT catch either; PLAN.md §11.4's
    soft-fail decision (ship the draft with the code-prepended banner
    instead) is the CALLER's job, exactly like `summarize_daily`'s own
    `SummarizeError` propagates rather than being caught here. A verified
    brief is better; an unverified brief on time beats no brief -- but that
    trade-off is decided once, at the call site, not duplicated into every
    function along the way.
    """
    resolved_now = now if now is not None else datetime.now(UTC)
    prompt = build_verify_prompt(draft_body_md, max_web_ops, resolved_now)
    text, visited_urls = run_codex_verify(prompt, model, timeout_seconds, effort, fallback)
    validate_output(text)
    text = text.replace("\\u0060", "`")
    widened = widen_allowed_urls(allowed_urls, visited_urls)
    text = enforce_link_allowlist(text, widened)
    text = renumber_citations(strip_tldr_citations(text))
    return text, widened
