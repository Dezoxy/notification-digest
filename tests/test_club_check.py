from unittest.mock import Mock

import pytest

from digest import club_check
from digest.club_trigger import ClubTriggerError


@pytest.mark.parametrize("generation", [None, 42])
def test_pending_is_read_only_without_digest_config(monkeypatch, capsys, generation):
    origin = "https://marker.example.test"
    token = "synthetic_" * 4
    monkeypatch.setenv("CLUB_TRIGGER_URL", origin)
    monkeypatch.setenv("CLUB_TRIGGER_TOKEN", token)
    pending = Mock(return_value=generation)
    monkeypatch.setattr(club_check, "pending_generation", pending)
    assert club_check.main(["--pending"]) == 0
    pending.assert_called_once_with(origin, token)
    out = capsys.readouterr().out
    assert str(generation or "none") in out
    assert origin not in out and token not in out


def test_pending_missing_settings(monkeypatch):
    monkeypatch.delenv("CLUB_TRIGGER_URL", raising=False)
    monkeypatch.delenv("CLUB_TRIGGER_TOKEN", raising=False)
    assert club_check.main(["--pending"]) == 1


def test_pending_unavailable(monkeypatch):
    monkeypatch.setattr(club_check, "club_trigger_settings", lambda: ("origin", "token"))
    monkeypatch.setattr(club_check, "pending_generation", Mock(side_effect=ClubTriggerError))
    assert club_check.main(["--pending"]) == 1


def test_smoke_never_contacts_marker(monkeypatch):
    pending = Mock()
    monkeypatch.setattr(club_check, "smoke", Mock())
    monkeypatch.setattr(club_check, "pending_generation", pending)
    assert club_check.main(["--smoke"]) == 0
    pending.assert_not_called()
