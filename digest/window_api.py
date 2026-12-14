"""One metered English window attempt, reserved in the leased state before sending."""

import json
import sqlite3
from datetime import UTC, datetime
from http.client import HTTPSConnection

from digest import cloud_context
from digest.config import Config
from digest.summarize import ModelRun, SummarizeError

MODEL = "gpt-6.2-sol"
EFFORT = "high"
OUTPUT_LIMIT = 16384
PROMPT_BYTES = 280_000
# One reservation per UTC day. Even the full 1.05M context at the long
# standard rates ($4/M input + $15/M output for 16,384 tokens) fits $5.
RESERVE_CENTS = 500
DAILY_CENTS = 500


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
                    "reasoning_effort": EFFORT,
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
            raise SummarizeError(f"window API HTTP {response.status}")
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
    if (cfg.codex_model, cfg.codex_effort) != (MODEL, EFFORT):
        raise SummarizeError("window API pricing not reviewed for configured model or effort")
    if len(prompt.encode("utf-8")) > PROMPT_BYTES:
        raise SummarizeError("window API prompt exceeds byte limit")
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
    except TimeoutError:
        raise SummarizeError("window API timed out") from None
    except OSError:
        raise SummarizeError("window API connection failed") from None
    except Exception:
        raise SummarizeError("window API invalid response") from None
    return output, ModelRun(MODEL, EFFORT, fallback=True)
