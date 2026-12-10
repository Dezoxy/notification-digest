"""One metered English window attempt, reserved in the leased state before sending."""

import json
import sqlite3
from datetime import UTC, datetime
from http.client import HTTPSConnection

from digest import cloud_context
from digest.config import Config
from digest.summarize import ModelRun, SummarizeError

MODEL = "gpt-4.1-mini-2025-04-14"
OUTPUT_LIMIT = 8192
# Full model context (1,047,576 tokens at $0.40/M) plus output ($1.60/M)
# costs under $0.44. Reserve $0.50 permanently, including ambiguous failures.
RESERVE_CENTS = 50
DAILY_CENTS = 100


def _complete(key: str, prompt: str, timeout: int) -> str:
    # A single HTTPS POST. http.client neither retries nor follows redirects.
    client = HTTPSConnection("api.openai.com", timeout=timeout)
    try:
        client.request(
            "POST",
            "/v1/chat/completions",
            body=json.dumps(
                {
                    "model": MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_completion_tokens": OUTPUT_LIMIT,
                    "service_tier": "default",
                    "store": False,
                }
            ),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        response = client.getresponse()
        if response.status != 200:
            raise ValueError
        choice = json.load(response)["choices"][0]
        message = choice["message"]
        if (
            choice["finish_reason"] != "stop"
            or message.get("refusal")
            or not isinstance(message.get("content"), str)
        ):
            raise ValueError
        return message["content"]
    finally:
        client.close()


def window_fallback(conn: sqlite3.Connection, cfg: Config, prompt: str) -> tuple[str, ModelRun]:
    slot = cloud_context.window_slot()
    if not slot or not cfg.window_api_key:
        raise SummarizeError("window API fallback unavailable")
    try:
        cloud_context.guard()
        day = datetime.now(UTC).date().isoformat()
        with conn:
            reserved = conn.execute(
                """
                INSERT INTO window_api_reservations (job, slot, attempt_day, reserved_cents)
                SELECT ?, ?, ?, ?
                WHERE (SELECT COALESCE(SUM(reserved_cents), 0) FROM window_api_reservations
                       WHERE attempt_day = ?) + ? <= ?
                ON CONFLICT(job, slot) DO NOTHING
            """,
                (*slot, day, RESERVE_CENTS, day, RESERVE_CENTS, DAILY_CENTS),
            ).rowcount
        if reserved != 1:
            raise SummarizeError("window API attempt or daily budget already reserved")
        cloud_context.checkpoint(conn)
        cloud_context.guard()
        if datetime.now(UTC).date().isoformat() != day:
            raise SummarizeError("UTC day changed during window API reservation")
        output = _complete(cfg.window_api_key, prompt, cfg.codex_timeout_seconds)
    except cloud_context.CloudSafetyError:
        cloud_context.report_failure("summarization")
        raise
    except SummarizeError:
        raise
    except Exception:
        raise SummarizeError("window API fallback failed") from None
    return output, ModelRun(MODEL, "none", fallback=True)
