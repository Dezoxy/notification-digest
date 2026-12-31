import sys
from unittest.mock import Mock

import pytest

from digest.club_check import smoke
from digest.collectors.club import ClubUnavailable


def test_smoke_refuses_native_mac_browser(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    page = Mock()
    monkeypatch.setattr("digest.club_check._page", page)
    with pytest.raises(ClubUnavailable, match="Linux"):
        smoke()
    page.assert_not_called()
