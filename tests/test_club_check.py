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


def test_member_check_only_reports_counts(monkeypatch, capsys):
    from contextlib import nullcontext

    url = "https://klub.kriptovadasz.hu/c/bitcoin/past"
    newer = "https://klub.kriptovadasz.hu/c/bitcoin/current"
    reader = Mock()
    reader.links.return_value = [newer, url]
    reader.article.return_value = ("Private headline", "Private text")
    monkeypatch.setattr(club_check, "open_club", Mock(return_value=nullcontext(reader)))
    monkeypatch.setattr(
        club_check, "club_login_settings", lambda: ("test@example.test", "synthetic")
    )
    monkeypatch.setattr(club_check, "club_start_url", lambda: url)
    assert club_check.main(["--member"]) == 0
    reader.article.assert_called_once_with(newer)
    out = capsys.readouterr().out
    assert "Latest body characters: 12" in out
    assert "newer than the checkpoint: 1" in out
    assert all(value not in out for value in (url, newer, "Private", "synthetic", "example.test"))


def test_member_requires_credentials(monkeypatch):
    monkeypatch.setattr(club_check, "club_login_settings", lambda: ("", ""))
    monkeypatch.setattr(club_check, "club_start_url", lambda: "")
    browser = Mock()
    monkeypatch.setattr(club_check, "open_club", browser)
    assert club_check.main(["--member"]) == 1
    browser.assert_not_called()
