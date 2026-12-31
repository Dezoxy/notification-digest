"""Offline tests for the Club notification marker client."""

import io
import json
from unittest.mock import Mock
from urllib import error

import pytest

from digest import club_trigger

ORIGIN = "https://marker.example"
TOKEN = "fixture-token"


@pytest.fixture
def http(monkeypatch):
    opener = Mock()
    factory = Mock(return_value=opener)
    monkeypatch.setattr(club_trigger.request, "build_opener", factory)

    def fake_open(status, body):
        response = io.BytesIO(body)
        response.status = status
        opener.open.return_value = response
        return opener.open

    return fake_open, factory


@pytest.mark.parametrize(
    "status,expected",
    [
        ({"generation": 0, "acknowledged": 0}, None),
        ({"generation": 5, "acknowledged": 5}, None),
        ({"generation": 6, "acknowledged": 5}, 6),
    ],
)
def test_pending_reads_bounded_marker_without_redirects(http, status, expected):
    fake_open, factory = http
    opened = fake_open(200, json.dumps(status).encode())

    assert club_trigger.pending_generation(ORIGIN, TOKEN) == expected
    req = opened.call_args.args[0]
    assert req.get_method() == "GET"
    assert req.full_url == ORIGIN + "/pending"
    assert req.get_header("User-agent") == "notification-digest/1.0"
    assert req.get_header("Authorization") == f"Bearer {TOKEN}"
    assert opened.call_args.kwargs["timeout"] == 5
    redirect_handler = factory.call_args.args[0]
    assert (
        redirect_handler.redirect_request(req, None, 307, "", {}, "https://other.example") is None
    )


def test_ack_posts_only_observed_generation(http):
    fake_open, _ = http
    opened = fake_open(204, b"")

    club_trigger.acknowledge_generation(ORIGIN, TOKEN, 6)

    req = opened.call_args.args[0]
    assert req.get_method() == "POST"
    assert req.full_url == ORIGIN + "/ack"
    assert req.get_header("User-agent") == "notification-digest/1.0"
    assert req.get_header("Authorization") == f"Bearer {TOKEN}"
    assert json.loads(req.data) == {"generation": 6}


@pytest.mark.parametrize(
    "body",
    [
        b"not-json",
        b"[]",
        b"{}",
        b'{"generation":true,"acknowledged":0}',
        b'{"generation":1,"acknowledged":2}',
        b'{"generation":0,"acknowledged":-1}',
        b'{"generation":9007199254740992,"acknowledged":0}',
        b" " * 1025,
    ],
)
def test_invalid_marker_response_is_rejected(http, body):
    fake_open, _ = http
    fake_open(200, body)

    with pytest.raises(club_trigger.ClubTriggerError):
        club_trigger.pending_generation(ORIGIN, TOKEN)


@pytest.mark.parametrize("status", [307, 401, 503])
def test_http_error_is_closed_and_redacted(http, status):
    _, factory = http
    response = io.BytesIO(TOKEN.encode())
    factory.return_value.open.side_effect = error.HTTPError(ORIGIN, status, TOKEN, {}, response)

    with pytest.raises(club_trigger.ClubTriggerError) as exc:
        club_trigger.pending_generation(ORIGIN, TOKEN)

    assert TOKEN not in str(exc.value)
    assert response.closed
