"""Read the Club feed in a disposable Playwright browser. Sign-in remains unconfigured."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from digest.collectors.club import FEED_URL, ORIGIN, ClubUnavailable, is_article_url

if TYPE_CHECKING:
    from playwright.sync_api import Page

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


@contextmanager
def open_club() -> Iterator[_ClubReader]:
    """Create a fresh context. No profile or credentials are loaded."""
    with _page() as page:
        yield _ClubReader(page)
