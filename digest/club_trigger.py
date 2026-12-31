"""Client for the authenticated Club notification marker."""

from __future__ import annotations

import json
from http.client import HTTPException
from urllib import error, request

_TIMEOUT_SECONDS = 5
_MAX_RESPONSE_BYTES = 1024
_MAX_GENERATION = (1 << 53) - 1


class ClubTriggerError(Exception):
    """The notification marker was unavailable or returned an invalid response."""


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(url: str, token: str, expected_status: int, data: bytes | None = None) -> bytes:
    try:
        req = request.Request(
            url,
            data=data,
            headers={
                "User-Agent": "notification-digest/1.0",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        with request.build_opener(_NoRedirect()).open(req, timeout=_TIMEOUT_SECONDS) as response:
            if response.status != expected_status:
                raise ClubTriggerError("unexpected marker status")
            payload = response.read(_MAX_RESPONSE_BYTES + 1)
    except (OSError, ValueError, HTTPException) as exc:
        if isinstance(exc, error.HTTPError):
            exc.close()
        raise ClubTriggerError("marker request failed") from None
    if len(payload) > _MAX_RESPONSE_BYTES:
        raise ClubTriggerError("marker response is too large")
    return payload


def pending_generation(origin: str, token: str) -> int | None:
    """Return the unacknowledged generation, if any."""
    payload = _request(origin + "/pending", token, 200)
    try:
        status = json.loads(payload)
    except (ValueError, RecursionError):
        raise ClubTriggerError("invalid marker response") from None
    if not isinstance(status, dict):
        raise ClubTriggerError("invalid marker response")
    generation = status.get("generation")
    acknowledged = status.get("acknowledged")
    if (
        type(generation) is not int
        or type(acknowledged) is not int
        or not 0 <= acknowledged <= generation <= _MAX_GENERATION
    ):
        raise ClubTriggerError("invalid marker generation")
    return generation if generation > acknowledged else None


def acknowledge_generation(origin: str, token: str, generation: int) -> None:
    """Acknowledge this generation without consuming arrivals received since it was read."""
    _request(origin + "/ack", token, 204, json.dumps({"generation": generation}).encode("ascii"))
