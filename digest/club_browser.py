"""Read the Club feed in a disposable Playwright browser. Use only the official sign-in form."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from digest.collectors.club import FEED_URL, ORIGIN, ClubUnavailable, is_article_url

if TYPE_CHECKING:
    from playwright.sync_api import Page

LOGIN_URL = "https://login.circle.so/sign_in?request_host=klub.kriptovadasz.hu"
_TIMEOUT_MS = 15_000
_FEED_LINK = "#kva-out a[href]:visible"
_ARTICLE_TITLE = "main h1:visible"
_ARTICLE_BODY = 'main .tiptap.ProseMirror[contenteditable="false"]'


@contextmanager
def _page() -> Iterator[Page]:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        raise ClubUnavailable("Club browser support requires the club extra.") from None

    try:
        with TemporaryDirectory() as home, sync_playwright() as playwright:
            browser = playwright.firefox.launch(
                headless=True,
                env={"HOME": home, "PATH": os.defpath},
            )
            try:
                page = browser.new_page(service_workers="block", accept_downloads=False)
                page.set_default_timeout(_TIMEOUT_MS)
                yield page
            finally:
                browser.close()
    except (Error, OSError):
        raise ClubUnavailable("Club browser could not complete the request.") from None


def _club_path(url: str) -> str:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if f"{parsed.scheme}://{parsed.netloc}" != ORIGIN or "\\" in url:
        return ""
    return parsed.path.rstrip("/")


class _ClubReader:
    def __init__(self, page: Page) -> None:
        self._page = page

    def _navigate(self, url: str) -> None:
        response = self._page.goto(url, wait_until="domcontentloaded")
        if response is not None and not response.ok:
            raise ClubUnavailable("Club page is unavailable. Check your Club sign-in.")
        if _club_path(self._page.url) != _club_path(url):
            raise ClubUnavailable("Club page is unavailable. Check your Club sign-in.")

    def links(self) -> list[str]:
        """Return absolute links rendered in the member feed."""
        self._navigate(FEED_URL)
        links = self._page.locator(_FEED_LINK)
        links.first.wait_for(state="visible")
        hrefs = links.evaluate_all("anchors => anchors.map(anchor => anchor.href)")
        if not hrefs or _club_path(self._page.url) != _club_path(FEED_URL):
            raise ClubUnavailable("Club feed is unavailable. Check your Club sign-in.")
        return hrefs

    def article(self, url: str) -> tuple[str, str]:
        """Read the visible article title and first post body."""
        if not is_article_url(url):
            raise ClubUnavailable("Club article URL is invalid.")
        self._navigate(url)
        title = self._page.locator(_ARTICLE_TITLE).first
        body = self._page.locator(_ARTICLE_BODY).first
        title.wait_for(state="visible")
        body.wait_for(state="visible")
        article_title, article_body = title.inner_text().strip(), body.inner_text().strip()
        if not article_title or not article_body or _club_path(self._page.url) != _club_path(url):
            raise ClubUnavailable("Club article is unavailable. Check your Club sign-in.")
        return article_title, article_body


def _require_login_origin(page: Page) -> None:
    parsed = urlsplit(page.url)
    if parsed.scheme != "https" or parsed.netloc != "login.circle.so":
        raise ClubUnavailable("Unexpected Club login destination.")


def _sign_in(page: Page, email: str, password: str) -> None:
    """One normal login attempt. Leave any interactive verification to a human."""
    if not email or not password:
        raise ClubUnavailable("Missing Club login settings.")
    stage = "opening the sign-in form"
    try:
        response = page.goto(LOGIN_URL, wait_until="domcontentloaded")
        if not response or not response.ok:
            raise ClubUnavailable("Club sign-in page is unavailable.")
        _require_login_origin(page)
        stage = "opening the email step"
        email_field = page.get_by_role("textbox", name="Email address", exact=True)
        email_field.wait_for(state="visible")
        _require_login_origin(page)
        email_field.fill(email)
        stage = "continuing past the email step"
        button = page.get_by_role("button", name="Continue", exact=True)
        _require_login_origin(page)
        button.click()
        stage = "opening the password step"
        password_field = page.locator('input[type="password"]:visible')
        password_field.wait_for(state="visible")
        _require_login_origin(page)
        password_field.fill(password)
        stage = "continuing past the password step"
        _require_login_origin(page)
        button.click()
        stage = "returning to the Club"
        page.wait_for_url(re.compile("^" + re.escape(ORIGIN) + "/"), wait_until="domcontentloaded")
    except ClubUnavailable:
        raise
    except Exception:
        # Playwright call logs can contain fill arguments or redirect URLs.
        raise ClubUnavailable(
            f"Club sign-in stopped while {stage}. Check for a challenge or login error."
        ) from None


@contextmanager
def open_club(email: str, password: str) -> Iterator[_ClubReader]:
    """Sign in once per browser run. Never export or reuse a browser profile."""
    with _page() as page:
        _sign_in(page, email, password)
        yield _ClubReader(page)
