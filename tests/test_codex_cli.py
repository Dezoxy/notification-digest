import json
import subprocess
from types import SimpleNamespace

import pytest

import digest.codex_cli as codex_cli
from digest.codex_cli import (
    DISABLED_FEATURES,
    CodexError,
    CodexResult,
    build_args,
    parse_events,
    run_exec,
    validate_model_id,
)
from digest.summarize import AllowanceExhausted, SummarizeError, run_codex


def _jsonl(*events) -> str:
    return "\n".join(json.dumps(event) for event in events)


def _message(text):
    return {"type": "item.completed", "item": {"type": "agent_message", "text": text}}


def _web(action, results=()):
    return {
        "type": "item.completed",
        "item": {"type": "web_search", "query": "q", "action": action, "results": list(results)},
    }


_DONE = {"type": "turn.completed", "usage": {"input_tokens": 120, "output_tokens": 30}}


def _answered(text="## Topic\n\nbody") -> str:
    return _jsonl({"type": "thread.started"}, {"type": "turn.started"}, _message(text), _DONE)


def _completed(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


# --- build_args ---


@pytest.mark.parametrize("effort", ["medium", "low"])
def test_build_args_locks_the_agent_down(effort):
    args = build_args("gpt-6.3-astra", effort)

    assert args[0] == "exec"
    assert args[-2:] == ["--json", "-"]
    for flag in ("--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules"):
        assert flag in args
    assert args[args.index("--sandbox") + 1] == "read-only"
    assert args[args.index("--model") + 1] == "gpt-6.3-astra"
    config = [args[i + 1] for i, arg in enumerate(args) if arg == "-c"]
    assert config == [
        f"model_reasoning_effort={effort}",
        "web_search=disabled",
        "cli_auth_credentials_store=file",
    ]
    disabled = [args[i + 1] for i, arg in enumerate(args) if arg == "--disable"]
    assert disabled == list(DISABLED_FEATURES)
    assert {"shell_tool", "unified_exec"} <= set(disabled)


def test_build_args_web_search_changes_only_the_web_setting():
    plain = build_args("gpt-6.2-sol", "high")
    web = build_args("gpt-6.2-sol", "high", web_search=True)

    assert "web_search=live" in web
    assert [a for a in web if a != "web_search=live"] == [
        a for a in plain if a != "web_search=disabled"
    ]


@pytest.mark.parametrize("model", ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna"])
def test_validate_model_id_accepts_codex_ids(model):
    assert validate_model_id(model)


@pytest.mark.parametrize("model", ["", "sonnet", "claude-opus-5-5", "gpt-", "GPT-6.2-sol", "gpt 6"])
def test_validate_model_id_rejects_everything_else(model):
    assert not validate_model_id(model)


# --- parse_events ---


def test_parse_events_answer_is_the_last_agent_message():
    stdout = _jsonl(_message("I'll open both pages."), _message("  ## Final\n"), _DONE)

    result, error, usage = parse_events(stdout)

    assert result == CodexResult(text="## Final")
    assert error is None
    assert usage == {"input_tokens": 120, "output_tokens": 30}


def test_parse_events_skips_notices_and_lines_that_are_not_json_objects():
    stdout = "\n".join(
        [
            json.dumps({"type": "error", "message": "Reconnecting... 2/5"}),
            "not json",
            "[1, 2]",
            _answered("ok"),
        ]
    )

    result, error, _usage = parse_events(stdout)

    assert result == CodexResult(text="ok")
    assert error is None


@pytest.mark.parametrize(
    "stdout",
    [
        "",
        _jsonl(_message("answer")),  # the turn never completed
        _jsonl(_DONE),  # completed without an answer
        _jsonl(_message("   "), _DONE),  # blank answer
    ],
)
def test_parse_events_without_a_completed_answer_has_no_result(stdout):
    result, error, _usage = parse_events(stdout)

    assert result is None
    assert error is None


def test_parse_events_failed_turn_has_no_result_even_after_an_answer():
    stdout = _jsonl(
        _message("partial"),
        _DONE,
        {"type": "turn.failed", "error": {"message": "unexpected status 401 Unauthorized"}},
    )

    result, error, _usage = parse_events(stdout)

    assert result is None
    assert error == "unexpected status 401 Unauthorized"


def test_parse_events_opened_pages_come_from_open_page_actions_only():
    stdout = _jsonl(
        _web(
            {"type": "search", "query": "q"},
            [{"type": "text_result", "url": "https://candidate.example/seen-not-read"}],
        ),
        _web(
            {"type": "open_page", "url": "https://docs.example/page#section"},
            [
                {"type": "text_result", "url": "https://docs.example/page"},
                {"type": "text_result", "url": "https://second.example/also-opened"},
            ],
        ),
        _web({"type": "open_page", "url": "https://docs.example/page"}),
        _message("See https://prose.example/never-opened"),
        _DONE,
    )

    result, _error, _usage = parse_events(stdout)

    # Requested URL first, then each page the call opened; first-seen order,
    # no duplicates. Search results and URLs in prose never count.
    assert result.opened_urls == (
        "https://docs.example/page#section",
        "https://docs.example/page",
        "https://second.example/also-opened",
    )


@pytest.mark.parametrize(
    "action, results",
    [
        (None, [{"url": "https://a.example/"}]),
        ({"type": "other"}, [{"url": "https://a.example/"}]),
        ({"type": "open_page"}, "not a list"),
        ({"type": "open_page", "url": 7}, [None, {"url": ""}, {"url": None}]),
    ],
)
def test_parse_events_malformed_web_items_add_no_urls(action, results):
    stdout = _jsonl(
        {"type": "item.completed", "item": {"type": "web_search", "action": action}}
        | {"results": results},
        {
            "type": "item.completed",
            "item": {"type": "web_search", "action": action, "results": results},
        },
        _message("answer"),
        _DONE,
    )

    result, _error, _usage = parse_events(stdout)

    assert result.opened_urls == ()


# --- run_exec ---


def test_run_exec_runs_codex_in_a_neutral_directory_with_only_the_given_env(monkeypatch):
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured.update(kwargs)
        return _completed(stdout=_answered("  ## Topic\n\nbody\n"))

    monkeypatch.setattr(codex_cli.subprocess, "run", fake_run)
    env = {"PATH": "/usr/bin", "CODEX_HOME": "/private/codex"}

    result = run_exec("the prompt ✓", "gpt-6.2-sol", 30, "high", env)

    assert result == CodexResult(text="## Topic\n\nbody")
    assert captured["argv"] == ["codex", *build_args("gpt-6.2-sol", "high")]
    assert captured["input"] == "the prompt ✓"
    assert captured["env"] is env
    assert captured["encoding"] == "utf-8"
    assert captured["timeout"] == 30
    assert "digest-codex-" in captured["cwd"]


def test_run_exec_web_search_returns_opened_urls(monkeypatch):
    stdout = _jsonl(
        _web({"type": "open_page", "url": "https://a.example/1"}), _message("## Verified"), _DONE
    )
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        return _completed(stdout=stdout)

    monkeypatch.setattr(codex_cli.subprocess, "run", fake_run)

    result = run_exec("prompt", "gpt-6.2-sol", 600, "high", {}, web_search=True)

    assert result.opened_urls == ("https://a.example/1",)
    assert "web_search=live" in captured["argv"]


def test_run_exec_logs_token_usage(monkeypatch, caplog):
    monkeypatch.setattr(
        codex_cli.subprocess, "run", lambda *args, **kwargs: _completed(stdout=_answered())
    )

    with caplog.at_level("INFO", logger="digest.codex_cli"):
        run_exec("prompt", "gpt-6.2-sol", 30, "high", {})

    assert "codex usage: model=gpt-6.2-sol input_tokens=120 output_tokens=30" in caplog.text


def test_run_exec_timeout_raises_codex_error(monkeypatch):
    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=kwargs["timeout"], output="SECRET")

    monkeypatch.setattr(codex_cli.subprocess, "run", fake_run)

    with pytest.raises(CodexError) as excinfo:
        run_exec("prompt", "gpt-6.2-sol", 30, "high", {})
    assert excinfo.value.reason == "timeout"
    assert excinfo.value.__cause__ is None


@pytest.mark.parametrize(
    "returncode, message, reason",
    [
        (1, "unexpected status 401 Unauthorized: Missing bearer", "auth"),
        (1, "Your refresh token was already used", "auth"),
        (1, "You've hit your usage limit", "usage_limit"),
        (1, "You’ve hit your usage limit. Try again at Dec 11th, 2026 1:35 AM.", "usage_limit"),
        (
            1,
            "You’ve hit your usage limit. Visit https://chatgpt.com/settings/usage "
            "to purchase more credits or try again later.",
            "usage_limit",
        ),
        (1, "unexpected status 429 Too Many Requests", "usage_limit"),
        (1, "This request was flagged as a possible usage policy violation", "refusal"),
        (1, "The 'gpt-6.2-terra' model is not supported", "cli_exit"),
        (1, "Usage policy violation: you have hit your usage limit", "usage_limit"),
        (1, "quota service timed out", "usage_limit"),
        (1, "401: You have hit your usage limit", "auth"),
        (0, "stream closed", "cli_error"),
    ],
)
def test_run_exec_classifies_a_failed_turn(monkeypatch, returncode, message, reason):
    stdout = _jsonl({"type": "turn.failed", "error": {"message": message}})
    monkeypatch.setattr(
        codex_cli.subprocess,
        "run",
        lambda *args, **kwargs: _completed(returncode=returncode, stdout=stdout),
    )

    with pytest.raises(CodexError) as excinfo:
        run_exec("prompt", "gpt-6.2-sol", 30, "high", {})
    assert excinfo.value.reason == reason
    assert excinfo.value.allowance_exhausted is message.startswith("You’ve hit your usage limit.")


@pytest.mark.parametrize(
    "returncode, stdout, reason",
    [(2, "", "cli_exit"), (0, "", "no_output"), (0, _jsonl(_DONE), "no_output")],
)
def test_run_exec_failure_without_an_error_event(monkeypatch, returncode, stdout, reason):
    monkeypatch.setattr(
        codex_cli.subprocess,
        "run",
        lambda *args, **kwargs: _completed(returncode=returncode, stdout=stdout),
    )

    with pytest.raises(CodexError) as excinfo:
        run_exec("prompt", "gpt-6.2-sol", 30, "high", {})
    assert excinfo.value.reason == reason


def test_run_exec_error_never_quotes_cli_output_or_the_prompt(monkeypatch):
    stdout = _jsonl({"type": "turn.failed", "error": {"message": "echo: SECRET-PROMPT-CONTENT"}})
    monkeypatch.setattr(
        codex_cli.subprocess,
        "run",
        lambda *args, **kwargs: _completed(returncode=1, stdout=stdout, stderr="SECRET-STDERR"),
    )

    with pytest.raises(CodexError) as excinfo:
        run_exec("SECRET-PROMPT-CONTENT", "gpt-6.2-sol", 30, "high", {})
    message = str(excinfo.value)
    assert "SECRET" not in message
    assert f"{len(stdout)} chars" in message
    assert f"{len('SECRET-STDERR')} chars" in message


_ALLOWANCE_MESSAGE = "You’ve hit your usage limit. Try again later."
_ALLOWANCE_NOTICE = {"type": "error", "message": _ALLOWANCE_MESSAGE}
_ALLOWANCE_FAILURE = {"type": "turn.failed", "error": {"message": _ALLOWANCE_MESSAGE}}


@pytest.mark.parametrize(
    "returncode, stdout, confirmed",
    [
        (1, _jsonl(_ALLOWANCE_FAILURE), True),
        (1, _jsonl({"type": "turn.started"}, _ALLOWANCE_NOTICE, _ALLOWANCE_FAILURE), True),
        (1, _jsonl(_DONE, _ALLOWANCE_FAILURE), False),
        (1, _jsonl(_ALLOWANCE_FAILURE, _DONE), False),
        (1, _jsonl(_ALLOWANCE_FAILURE, _ALLOWANCE_FAILURE), False),
        (1, "{broken\n" + _jsonl(_ALLOWANCE_FAILURE), False),
        (1, _jsonl([], _ALLOWANCE_FAILURE), False),
        (1, _jsonl({"type": "thread.started"}, _ALLOWANCE_FAILURE), False),
        (1, _jsonl({"type": "error", "message": []}, _ALLOWANCE_FAILURE), False),
        (
            1,
            _jsonl(
                {
                    "type": "item.completed",
                    "item": {"id": "item_0", "type": "error", "message": "unexpected error"},
                },
                _ALLOWANCE_FAILURE,
            ),
            False,
        ),
        (
            1,
            _jsonl({"type": "error", "message": "content policy refusal"}, _ALLOWANCE_FAILURE),
            False,
        ),
        (0, _jsonl(_ALLOWANCE_FAILURE), False),
        (-9, _jsonl(_ALLOWANCE_FAILURE), False),
    ],
)
def test_allowance_failure_requires_a_consistent_failed_turn(
    monkeypatch, returncode, stdout, confirmed
):
    monkeypatch.setattr(
        codex_cli.subprocess,
        "run",
        lambda *a, **k: _completed(returncode=returncode, stdout=stdout),
    )
    with pytest.raises(CodexError) as excinfo:
        run_exec("prompt", "gpt-6.2-sol", 30, "high", {})
    assert excinfo.value.reason == "usage_limit"
    assert excinfo.value.allowance_exhausted is confirmed

    with pytest.raises(SummarizeError) as wrapped:
        run_codex("prompt", "gpt-6.2-sol", 30, "high")
    assert type(wrapped.value) is (AllowanceExhausted if confirmed else SummarizeError)
