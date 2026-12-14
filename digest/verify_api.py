"""Responses API transport for the daily verification fallback."""

from urllib.parse import urlsplit

from digest.summarize import SummarizeError


def complete_verification(
    key: str, prompt: str, timeout: int, model: str, effort: str, *, max_web_ops: int = 4
) -> tuple[str, list[str]]:
    """Return verified markdown and the HTTP(S) pages opened by the hosted tool."""
    from digest.window_api import post_json

    max_tool_calls = min(4, max_web_ops)
    if max_tool_calls < 1:
        raise SummarizeError("verification API requires a positive web call limit")
    response = post_json(
        key,
        "/v1/responses",
        {
            "model": model,
            "input": prompt,
            "reasoning": {"effort": effort},
            "tools": [{"type": "web_search"}],
            "max_tool_calls": max_tool_calls,
            "max_output_tokens": 16384,
            "store": False,
            "service_tier": "default",
        },
        timeout,
    )
    try:
        return _parse_response(response, max_tool_calls)
    except ValueError:
        raise SummarizeError("verification API invalid response") from None


def _parse_response(response: object, max_tool_calls: int) -> tuple[str, list[str]]:
    if not isinstance(response, dict):
        raise ValueError
    output = response.get("output")
    if (
        response.get("status") != "completed"
        or response.get("error") is not None
        or response.get("incomplete_details") is not None
        or not isinstance(output, list)
    ):
        raise ValueError

    text_parts = []
    opened_urls = []
    web_calls = 0
    for item in output:
        if not isinstance(item, dict):
            raise ValueError
        match item.get("type"):
            case "reasoning":
                continue
            case "web_search_call":
                if item.get("status") != "completed":
                    raise ValueError
                web_calls += 1
                action = item.get("action")
                if not isinstance(action, dict):
                    raise ValueError
                match action.get("type"):
                    case "open_page":
                        opened_urls.append(_opened_url(action))
                    case "search" | "find_in_page":
                        continue
                    case _:
                        raise ValueError
            case "message":
                content = item.get("content")
                if (
                    item.get("status") != "completed"
                    or item.get("role") != "assistant"
                    or not isinstance(content, list)
                ):
                    raise ValueError
                for part in content:
                    if (
                        not isinstance(part, dict)
                        or part.get("type") != "output_text"
                        or not isinstance(part.get("text"), str)
                    ):
                        raise ValueError
                    text_parts.append(part["text"])
            case _:
                raise ValueError

    text = "\n".join(text_parts).strip()
    if not text or not 1 <= web_calls <= max_tool_calls:
        raise ValueError
    return text, list(dict.fromkeys(opened_urls))


def _opened_url(action: dict) -> str:
    url = action.get("url")
    if not isinstance(url, str) or any(char.isspace() for char in url):
        raise ValueError
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError
    # Validate the port now so downstream allowlist normalization cannot fail.
    _ = parsed.port
    return url
