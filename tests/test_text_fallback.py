from unittest.mock import Mock

import pytest

from digest import daily, patreon, positions, summarize, translate, weekly
from digest.state import Item
from digest.summarize import AllowanceExhausted, ModelRun, SafeguardsRefusalError, SummarizeError

_VALID_BRIEF = "**TL;DR:** Example.\n\n## A section\n\nDetails.\n"


@pytest.mark.parametrize(
    ("module", "lane", "args", "effort"),
    [
        (summarize, summarize.summarize, ([], [], "", "m", 90, "xhigh"), "xhigh"),
        (daily, daily.summarize_daily, ([], set(), "m", 90, "high"), "high"),
        (weekly, weekly.summarize_weekly, ([], set(), "m", 90, "medium"), "medium"),
        (positions, positions.summarize_positions, ([], "", "m", 90), "medium"),
        (
            patreon,
            patreon.summarize_post,
            (
                Item(
                    source="patreon",
                    source_id="post-1",
                    chat_id=None,
                    author=None,
                    text="Example post",
                    url="https://example.com/post",
                    fetched_at="2026-12-01T10:00:00+00:00",
                ),
                "m",
                90,
            ),
            "medium",
        ),
        (
            translate,
            translate.translate_digest,
            (_VALID_BRIEF, set(), "m", 90, "refusal-retry", "low"),
            "low",
        ),
    ],
)
@pytest.mark.parametrize("valid", [True, False], ids=["valid", "invalid"])
def test_text_lanes_use_and_validate_allowance_fallback(
    monkeypatch, module, lane, args, effort, valid
):
    primary = Mock(side_effect=AllowanceExhausted("confirmed"))
    monkeypatch.setattr(module, "run_codex", primary)
    provenance = ModelRun(model="api-model", effort=effort, fallback=True)
    output = "NO-SIGNAL" if module is positions else _VALID_BRIEF
    fallback = Mock(return_value=(output if valid else "Refusal without a heading", provenance))

    if not valid and module is not translate:
        with pytest.raises(SummarizeError):
            lane(*args, fallback=fallback)
    else:
        result = lane(*args, fallback=fallback)
        if not valid or module is positions:
            assert result is None
        elif module is patreon:
            assert result == _VALID_BRIEF
        else:
            assert result[0] == _VALID_BRIEF
            assert result[-1] == provenance

    primary.assert_called_once()
    prompt = primary.call_args.args[0]
    assert prompt
    fallback.assert_called_once_with(prompt, "m", 90, effort)


def test_translation_retry_allowance_failure_stays_subscription_only(monkeypatch):
    primary = Mock(
        side_effect=[
            SafeguardsRefusalError("refused"),
            AllowanceExhausted("confirmed"),
        ]
    )
    monkeypatch.setattr(translate, "run_codex", primary)
    fallback = Mock()

    result = translate.translate_digest(
        _VALID_BRIEF, set(), "m", 90, "refusal-retry", "low", fallback
    )

    assert result is None
    assert [call.args[1] for call in primary.call_args_list] == ["m", "refusal-retry"]
    fallback.assert_not_called()


@pytest.mark.parametrize(
    "side_effect",
    [SummarizeError("unconfirmed"), None],
    ids=["ordinary-error", "invalid-output"],
)
def test_run_model_uses_fallback_only_for_confirmed_allowance_failure(side_effect):
    primary = Mock(return_value="Refusal without a heading", side_effect=side_effect)
    fallback = Mock()

    with pytest.raises(SummarizeError):
        summarize.run_model(primary, "m", "high", summarize.validate_output, fallback)

    fallback.assert_not_called()
