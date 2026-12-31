from __future__ import annotations

import sys
from contextlib import nullcontext
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call

import pytest

from digest import club_browser
from digest.club_browser import LOGIN_URL, open_club
from digest.collectors.club import FEED_URL, ORIGIN, ClubUnavailable

ARTICLE = f"{ORIGIN}/c/bitcoin/test-article"


class PlaywrightError(Exception):
    pass


@pytest.fixture
def firefox(monkeypatch):
    monkeypatch.setattr(club_browser, "_sign_in", Mock())
    page = Mock(url=FEED_URL)

    def navigate(url, *, wait_until):
        assert wait_until == "domcontentloaded"
        page.url = url
        return SimpleNamespace(ok=True)

    page.goto.side_effect = navigate
    context = Mock()
    context.new_page.return_value = page
    firefox = Mock()
    firefox.launch.return_value = context
    playwright = ModuleType("playwright.sync_api")
    playwright.Error = PlaywrightError
    playwright.sync_playwright = lambda: nullcontext(SimpleNamespace(firefox=firefox))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", playwright)
    return page, context, firefox.launch


def test_read_visible_feed_links_and_article(firefox):
    page, context, launch = firefox
    links, title, body = Mock(), Mock(), Mock()
    links.evaluate_all.return_value = [ARTICLE]
    title.first.inner_text.return_value = " Test title "
    body.first.inner_text.return_value = " Test body "
    page.locator.side_effect = {
        "#kva-out a[href]:visible": links,
        "main h1:visible": title,
        'main .tiptap.ProseMirror[contenteditable="false"]': body,
    }.__getitem__

    with open_club("test@example.test", "synthetic") as reader:
        assert reader.links() == [ARTICLE]
        assert reader.article(ARTICLE) == ("Test title", "Test body")

    context.new_page.assert_called_once_with(service_workers="block", accept_downloads=False)
    assert launch.call_args.kwargs["headless"] is True
    assert set(launch.call_args.kwargs["env"]) == {"HOME", "PATH"}
    assert page.goto.call_args_list == [
        call(FEED_URL, wait_until="domcontentloaded"),
        call(ARTICLE, wait_until="domcontentloaded"),
    ]
    body.first.wait_for.assert_called_once_with(state="visible")
    context.close.assert_called_once()


def test_redirect_fails_closed_before_reading_page(firefox):
    page, context, _launch = firefox
    page.url = f"{ORIGIN}/users/sign_in"
    page.goto.side_effect = None
    page.goto.return_value = SimpleNamespace(ok=True)

    with (
        pytest.raises(ClubUnavailable, match="Check your Club sign-in"),
        open_club("test@example.test", "synthetic") as reader,
    ):
        reader.links()

    page.locator.assert_not_called()
    context.close.assert_called_once()


def test_timeout_is_sanitized_and_closes_firefox(firefox):
    page, context, _launch = firefox
    page.locator.return_value.first.wait_for.side_effect = PlaywrightError(
        "timeout; private browser details"
    )

    with pytest.raises(ClubUnavailable, match="^Club browser could not complete the request.$"):
        with open_club("test@example.test", "synthetic") as reader:
            reader.article(ARTICLE)

    context.close.assert_called_once()


def test_invalid_article_url_never_navigates(firefox):
    page, _context, _launch = firefox

    with (
        open_club("test@example.test", "synthetic") as reader,
        pytest.raises(ClubUnavailable, match="URL is invalid"),
    ):
        reader.article("https://example.test/c/bitcoin/test-article")

    page.goto.assert_not_called()


def test_empty_article_body_fails_closed(firefox):
    page, _context, _launch = firefox
    title, body = Mock(), Mock()
    title.first.inner_text.return_value = "Visible title"
    body.first.inner_text.return_value = " "
    page.locator.side_effect = [title, body]

    with (
        open_club("test@example.test", "synthetic") as reader,
        pytest.raises(ClubUnavailable, match="Club article is unavailable"),
    ):
        reader.article(ARTICLE)


@pytest.mark.parametrize("stage", ["email", "password", "redirect", "success"])
def test_login_is_one_attempt_and_never_logs_credentials(stage):
    page = Mock(url=LOGIN_URL)
    button = Mock()
    email = Mock()
    password = page.locator.return_value
    page.get_by_role.side_effect = [email, button]
    error = PlaywrightError("secret details from a fill action")
    if stage == "email":
        button.click.side_effect = error
    if stage == "password":
        button.click.side_effect = [None, error]
    if stage == "redirect":
        page.wait_for_url.side_effect = error
    if stage == "success":
        club_browser._sign_in(page, "test@example.test", "synthetic")
        page.wait_for_url.assert_called_once()
    else:
        with pytest.raises(ClubUnavailable, match="sign-in stopped") as exc:
            club_browser._sign_in(page, "test@example.test", "synthetic")
        assert "secret details" not in str(exc.value)
    email.fill.assert_called_once_with("test@example.test")
    assert button.click.call_count == (1 if stage == "email" else 2)
    assert password.fill.call_count == int(stage != "email")


@pytest.mark.parametrize(
    "target", ["http://login.circle.so/", "https://login.circle.so.example.test/"]
)
def test_login_refuses_credentials_after_untrusted_navigation(target):
    page = Mock(url=target)
    with pytest.raises(ClubUnavailable, match="destination"):
        club_browser._sign_in(page, "test@example.test", "synthetic")
    page.get_by_role.assert_not_called()


def test_password_is_withheld_after_unexpected_redirect():
    page = Mock(url=LOGIN_URL)
    button = Mock()
    page.get_by_role.side_effect = [Mock(), button]
    button.click.side_effect = lambda: setattr(page, "url", "https://example.test/")
    with pytest.raises(ClubUnavailable, match="destination"):
        club_browser._sign_in(page, "test@example.test", "synthetic")
    page.locator.return_value.fill.assert_not_called()
