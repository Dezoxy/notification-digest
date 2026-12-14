"""Allowance-only API requests, reserved in the leased state before sending."""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from http.client import HTTPSConnection

from digest import cloud_context
from digest.config import Config
from digest.summarize import ModelRun, SummarizeError

MODEL = "gpt-6.2-sol"
EFFORT = "high"
WINDOW_JOBS = frozenset({"daytime", "overnight", "evening"})
TASK_JOBS = {
    "window": WINDOW_JOBS,
    "daily": {"daily"},
    "weekly": {"weekly"},
    "translation": WINDOW_JOBS | {"daily", "weekly"},
    "verification": {"daily"},
    "positions": {"positions"},
    "patreon": {"patreon"},
}
OUTPUT_LIMIT = 16384
PROMPT_BYTES = 280_000
MONTHLY_CENTS = 10_000


def _reservation_cents(task: str, prompt_bytes: int) -> int:
    # Hosted search supplies additional input. Allow the full 1.05M context
    # at $5/M, 16,384 output tokens at $15/M and four $0.01 tool calls.
    if task == "verification":
        return 600
    # For text, budget one token per UTF-8 byte plus message framing.
    # Long-context 30-minute cache writes / output per million tokens:
    # Sol $5 / $15, Terra $2.50 / $7.50. Round up to whole cents.
    units_per_cent = 4000 if task == "translation" else 2000
    units = prompt_bytes + 2048 + 3 * OUTPUT_LIMIT
    return (units + units_per_cent - 1) // units_per_cent


def post_json(key: str, path: str, body: dict, timeout: int) -> dict:
    """Send once without redirects or retries. Never include a response body in errors."""
    client = HTTPSConnection("api.openai.com", timeout=timeout)
    try:
        client.request(
            "POST",
            path,
            body=json.dumps(body),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        response = client.getresponse()
        if response.status != 200:
            raise SummarizeError(f"fallback API HTTP {response.status}")
        return json.load(response)
    finally:
        client.close()


def _complete(key: str, prompt: str, timeout: int, model: str, effort: str) -> str:
    result = post_json(
        key,
        "/v1/chat/completions",
        {
            "model": model,
            "reasoning_effort": effort,
            "messages": [{"role": "user", "content": prompt}],
            "max_completion_tokens": OUTPUT_LIMIT,
            "service_tier": "default",
            "store": False,
        },
        timeout,
    )
    choice = result["choices"][0]
    message = choice["message"]
    if (
        choice["finish_reason"] != "stop"
        or message.get("refusal")
        or not isinstance(message.get("content"), str)
        or not message["content"].strip()
    ):
        raise ValueError
    return message["content"]


def enabled_for_job(cfg: Config, job: str) -> bool:
    """Only enable durable reservations in jobs that can use the configured tasks."""
    return bool(cfg.fallback_api_key) and any(job in TASK_JOBS[task] for task in cfg.fallback_tasks)


def fallback_options(
    conn: sqlite3.Connection, cfg: Config, task: str, post_id: str = ""
) -> dict[str, Callable]:
    """Only attach a callback for a matching scheduled job with an explicit opt-in."""
    slot = cloud_context.fallback_slot()
    if (
        not slot
        or task not in cfg.fallback_tasks
        or not cfg.fallback_api_key
        or slot[0] not in TASK_JOBS[task]
    ):
        return {}
    return {
        "fallback": lambda prompt, model, timeout, effort: _attempt(
            conn, cfg, task, post_id, prompt, model, timeout, effort
        )
    }


def _attempt(
    conn: sqlite3.Connection,
    cfg: Config,
    task: str,
    post_id: str,
    prompt: str,
    model: str,
    timeout: int,
    effort: str,
) -> tuple[str, ModelRun] | tuple[str, list[str]]:
    slot = cloud_context.fallback_slot()
    if (
        not slot
        or task not in cfg.fallback_tasks
        or not cfg.fallback_api_key
        or slot[0] not in TASK_JOBS[task]
    ):
        raise SummarizeError("API fallback unavailable")
    job, scheduled = slot
    # Keep the original window keys valid. Each other step has its own identity.
    if task == "patreon":
        if not post_id:
            raise SummarizeError("missing post identity")
        scheduled += ":" + hashlib.sha256(post_id.encode()).hexdigest()
    elif task in {"translation", "verification"}:
        job += ":" + task
    expected = {
        "translation": ("gpt-6.1-terra", "high"),
        "patreon": (MODEL, "medium"),
    }.get(task, (MODEL, EFFORT))
    if (model, effort) != expected:
        raise SummarizeError("fallback API pricing not reviewed for configured model or effort")
    prompt_bytes = len(prompt.encode("utf-8"))
    if prompt_bytes > PROMPT_BYTES:
        raise SummarizeError("fallback API prompt exceeds byte limit")
    cents = _reservation_cents(task, prompt_bytes)
    try:
        cloud_context.guard()
        day = datetime.now(UTC).date().isoformat()
        with conn:
            reserved = conn.execute(
                """
                INSERT INTO window_api_reservations (job, slot, attempt_day, reserved_cents)
                SELECT ?, ?, ?, ?
                WHERE (SELECT COALESCE(SUM(reserved_cents), 0) FROM window_api_reservations
                       WHERE substr(attempt_day, 1, 7) = ?) + ? <= ?
                ON CONFLICT(job, slot) DO NOTHING
            """,
                (job, scheduled, day, cents, day[:7], cents, MONTHLY_CENTS),
            ).rowcount
        if reserved != 1:
            raise SummarizeError("fallback API attempt or monthly budget already reserved")
        cloud_context.checkpoint(conn)
        cloud_context.guard()
        if datetime.now(UTC).date().isoformat()[:7] != day[:7]:
            raise SummarizeError("UTC month changed during fallback API reservation")
        if task == "verification":
            from digest.verify_api import complete_verification

            return complete_verification(
                cfg.fallback_api_key,
                prompt,
                timeout,
                model,
                effort,
                max_web_ops=cfg.verify_daily_max_web_ops,
            )
        output = _complete(cfg.fallback_api_key, prompt, timeout, model, effort)
    except cloud_context.CloudSafetyError:
        cloud_context.report_failure("summarization")
        raise
    except SummarizeError:
        raise
    except TimeoutError:
        raise SummarizeError("fallback API timed out") from None
    except OSError:
        raise SummarizeError("fallback API connection failed") from None
    except Exception:
        raise SummarizeError("fallback API invalid response") from None
    return output, ModelRun(model, effort, fallback=True)
