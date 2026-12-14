import pytest

from digest import verify, window_api
from digest.codex_cli import CodexError
from digest.summarize import SummarizeError
from digest.verify_api import complete_verification

_OPENED = "https://opened.example/report"
_RESULT = "https://result.example/report"


def _web(action_type, **details):
    return {
        "type": "web_search_call",
        "status": "completed",
        "action": {"type": action_type, **details},
    }


def _message(*parts):
    return {"type": "message", "status": "completed", "role": "assistant", "content": list(parts)}


def test_verified_api_cites_only_opened_pages(monkeypatch):
    def codex_quota(*args, **kwargs):
        raise CodexError("usage_limit", "fixture", allowance_exhausted=True)

    def post_json(key, path, body, timeout):
        assert (key, path, timeout) == ("fake", "/v1/responses", 45)
        assert body == {
            "model": "model",
            "input": body["input"],
            "reasoning": {"effort": "high"},
            "tools": [{"type": "web_search"}],
            "max_tool_calls": 3,
            "max_output_tokens": 16384,
            "store": False,
            "service_tier": "default",
        }
        assert "Draft body" in body["input"]
        return {
            "status": "completed",
            "output": [
                _web("search", sources=[{"type": "url", "url": _RESULT}]),
                _web("open_page", url=_OPENED),
                _web("open_page", url=_OPENED),
                _message(
                    {
                        "type": "output_text",
                        "text": f"## Section\n\nOpened[¹]({_OPENED}). Search result[²]({_RESULT}).",
                        "annotations": [{"type": "url_citation", "url": _RESULT}],
                    }
                ),
            ],
        }

    monkeypatch.setattr(verify, "run_exec", codex_quota)
    monkeypatch.setattr(window_api, "post_json", post_json)
    text, widened = verify.verify_daily(
        "## Draft body",
        set(),
        "model",
        45,
        "high",
        3,
        fallback=lambda prompt, model, timeout, effort: complete_verification(
            "fake", prompt, timeout, model, effort, max_web_ops=3
        ),
    )
    assert _OPENED in text and _OPENED in widened
    assert _RESULT not in text and _RESULT not in widened


@pytest.mark.parametrize("reason", ["usage_limit", "auth", "timeout", "refusal"])
def test_verify_api_requires_confirmed_allowance(monkeypatch, reason):
    def codex_failure(*args, **kwargs):
        raise CodexError(reason, "fixture")

    def unexpected_fallback(*args):
        pytest.fail("unconfirmed Codex failure attempted the fallback")

    monkeypatch.setattr(verify, "run_exec", codex_failure)
    with pytest.raises(verify.VerificationUnavailable, match=reason):
        verify.run_codex_verify("prompt", "model", 45, "high", unexpected_fallback)


def test_verify_api_failure_uses_verification_soft_failure(monkeypatch):
    def codex_quota(*args, **kwargs):
        raise CodexError("usage_limit", "fixture", allowance_exhausted=True)

    def fallback(*args):
        raise SummarizeError("private response detail")

    monkeypatch.setattr(verify, "run_exec", codex_quota)
    with pytest.raises(verify.VerificationUnavailable) as failure:
        verify.run_codex_verify("prompt", "model", 45, "high", fallback)
    assert str(failure.value) == "verification API fallback failed"


@pytest.mark.parametrize(
    ("status", "items"),
    [
        ("incomplete", [_web("search")]),
        ("completed", []),
        ("completed", [_web("open_page", url="https://invalid.example:port")]),
        ("completed", [_web("search"), _message({"type": "refusal", "refusal": "fixture"})]),
        ("completed", [_web("search"), _message({"type": "output_text", "text": []})]),
    ],
)
def test_verify_api_rejects_untrustworthy_responses(monkeypatch, status, items):
    message = _message({"type": "output_text", "text": "## Section\n\nDetails."})
    monkeypatch.setattr(
        window_api, "post_json", lambda *args: {"status": status, "output": [*items, message]}
    )
    with pytest.raises(SummarizeError, match="verification API invalid response"):
        complete_verification("fake", "prompt", 45, "model", "high")
