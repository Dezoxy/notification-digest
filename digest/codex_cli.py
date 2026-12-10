"""One `codex exec` call on the owner's ChatGPT subscription.

Every model call in this codebase goes through `run_exec`: the toolless
summarization calls (digest/summarize.py's `run_codex`) and the one call that
may use the web (digest/verify.py's `run_codex_verify`).

`codex exec` runs a full coding agent, and the prompt is built from scraped
Telegram/X text. The prompt-level "items are data" guard is not a boundary, so
the agent is locked down here instead: a read-only sandbox, no user config or
rules, an ephemeral session, and every feature that lets it act disabled by
name. An unknown `--disable` name is a hard CLI error, so CI checks
`DISABLED_FEATURES` against the pinned CLI in the image.

There is no API key and no pay-per-token path. The login is the file
`auth.json` in `CODEX_HOME`; digest/codex_auth.py keeps it in Key Vault for the
Azure jobs.

Errors never carry CLI output: it can echo the prompt, and messages are logged.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Features that let the agent act on the machine or reach other services.
DISABLED_FEATURES = (
    "shell_tool",
    "unified_exec",
    "browser_use",
    "computer_use",
    "apps",
    "plugins",
    "memories",
)

_MODEL_ID_RE = re.compile(r"^gpt-[a-z0-9][a-z0-9.-]*$")

# Matched against the CLI's own failure message, which is never logged.
# Observed against codex-cli 0.172.0: a missing login is "unexpected status 401
# Unauthorized". The usage-limit and refusal wordings are not yet observed.
_AUTH_RE = re.compile(r"\b401\b|unauthorized|logged out|sign in again|refresh token", re.I)
# Whole messages from codex-rs/protocol/src/error.rs at rust-v0.174.0.
# Accept fixed personal-plan copy and reset timestamps, never arbitrary promo text.
_RESET_TIME = (
    r"(?:(?:[A-Z][a-z]{2}) [0-9]{1,2}(?:st|nd|rd|th), [0-9]{4} )?[0-9]{1,2}:[0-9]{2} [AP]M"
)
_USAGE_LIMIT_RE = re.compile(
    r"you(?:['’]ve| have) hit your usage limit[.!]?"
    r"(?: (?:upgrade to pro \(https://chatgpt\.com/explore/pro\), )?"
    r"visit https://chatgpt\.com/settings/usage to purchase more credits or)?"
    rf"(?: (?:please )?try again (?:later|at {_RESET_TIME})[.!]?)?",
    re.I,
)
_REFUSAL_RE = re.compile(r"flagged|usage polic|content polic|safety", re.I)


class CodexError(Exception):
    """A failed `codex exec` call. `reason` is safe to log; the CLI's output is not.

    `reason` is one of: timeout, auth, usage_limit, refusal, cli_exit,
    cli_error, no_output.
    """

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"codex exec failed ({reason}): {detail}")
        self.reason = reason


@dataclass(frozen=True)
class CodexResult:
    """The final answer, and the pages the web tool opened (empty without web search)."""

    text: str
    opened_urls: tuple[str, ...] = ()


def validate_model_id(model: str) -> bool:
    """True when `model` has the shape of a Codex model id (`gpt-...`)."""
    return bool(_MODEL_ID_RE.match(model))


def build_args(model: str, effort: str, *, web_search: bool = False) -> list[str]:
    """The `codex exec` arguments for one locked-down call."""
    args = [
        "exec",
        "--skip-git-repo-check",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--sandbox",
        "read-only",
        "--model",
        model,
        "-c",
        f"model_reasoning_effort={effort}",
        "-c",
        f"web_search={'live' if web_search else 'disabled'}",
        "-c",
        "cli_auth_credentials_store=file",
    ]
    for feature in DISABLED_FEATURES:
        args += ["--disable", feature]
    # `--json` prints one event per line; `-` reads the prompt from stdin.
    return [*args, "--json", "-"]


def _opened_urls(item: dict) -> list[str]:
    """URLs of one `web_search` item that opened pages; none for a search.

    A search lists candidate links the model has seen, not pages it read, so
    only `open_page` counts. One call can open several pages: `action.url` is
    the first requested URL and `results` lists each page opened.
    """
    action = item.get("action")
    if not isinstance(action, dict) or action.get("type") != "open_page":
        return []
    results = item.get("results")
    candidates = [action.get("url")]
    if isinstance(results, list):
        candidates += [result.get("url") for result in results if isinstance(result, dict)]
    return [url for url in candidates if isinstance(url, str) and url.strip()]


def parse_events(stdout: str) -> tuple[CodexResult | None, str | None, dict | None]:
    """Reduce the JSONL event stream to (result, error message, usage).

    The answer is the last `agent_message`: the model may send a short note
    before it uses a tool. A turn that failed, or never completed, has no
    result. Lines that are not JSON objects are skipped; a skipped web item can
    only shrink `opened_urls`, which makes the caller stricter, never looser.
    """
    text: str | None = None
    error: str | None = None
    usage: dict | None = None
    completed = False
    ambiguous_error = False
    urls: dict[str, None] = {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        item = event.get("item")
        if kind == "item.completed" and isinstance(item, dict):
            if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                text = item["text"]
            elif item.get("type") == "web_search":
                urls.update(dict.fromkeys(_opened_urls(item)))
        elif kind == "turn.completed":
            completed = True
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else None
        elif kind == "error":
            message = event.get("message")
            if not isinstance(message, str) or not _USAGE_LIMIT_RE.fullmatch(message.strip()):
                ambiguous_error = True
        elif kind == "turn.failed":
            failure = event.get("error")
            message = failure.get("message") if isinstance(failure, dict) else None
            error = "multiple turn failures" if error else str(message or "turn failed")
    if ambiguous_error and error and _USAGE_LIMIT_RE.fullmatch(error.strip()):
        error = "ambiguous turn failure"
    if error is not None or not completed or text is None or not text.strip():
        return None, error, usage
    return CodexResult(text=text.strip(), opened_urls=tuple(urls)), None, usage


def _failure_reason(returncode: int, error: str | None) -> str:
    if error:
        for reason, pattern in (
            ("auth", _AUTH_RE),
            ("refusal", _REFUSAL_RE),
        ):
            if pattern.search(error):
                return reason
        if _USAGE_LIMIT_RE.fullmatch(error.strip()):
            return "usage_limit"
    return "cli_exit" if returncode != 0 else "cli_error" if error else "no_output"


def run_exec(
    prompt: str,
    model: str,
    timeout_seconds: int,
    effort: str,
    env: dict[str, str],
    *,
    web_search: bool = False,
) -> CodexResult:
    """Run one prompt through `codex exec` and return its answer.

    `env` is the whole environment of the subprocess (digest/config.py's
    `codex_subprocess_env`), never inherited. The working directory is a fresh
    empty one, so no AGENTS.md or git state reaches the model.

    Raises `CodexError` on a timeout, a non-zero exit, a failed turn or an
    empty answer.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="digest-codex-") as neutral_cwd:
            completed = subprocess.run(
                ["codex", *build_args(model, effort, web_search=web_search)],
                input=prompt,
                capture_output=True,
                text=True,
                # The prompt carries raw non-ASCII text and `env` has no locale.
                encoding="utf-8",
                timeout=timeout_seconds,
                env=env,
                cwd=neutral_cwd,
            )
    except subprocess.TimeoutExpired:
        raise CodexError("timeout", f"timed out after {timeout_seconds}s") from None

    result, error, usage = parse_events(completed.stdout)
    if usage is not None:
        logger.info(
            "codex usage: model=%s input_tokens=%s output_tokens=%s",
            model,
            usage.get("input_tokens"),
            usage.get("output_tokens"),
        )
    if completed.returncode != 0 or result is None:
        raise CodexError(
            _failure_reason(completed.returncode, error),
            f"exit {completed.returncode} (stdout suppressed, {len(completed.stdout)} chars; "
            f"stderr suppressed, {len(completed.stderr)} chars)",
        )
    return result
