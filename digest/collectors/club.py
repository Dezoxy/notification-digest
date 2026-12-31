"""Collect new member posts from the owner's Klub browser session."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from urllib.parse import urlsplit

from digest.collectors.base import CollectResult
from digest.state import Item

logger = logging.getLogger(__name__)

ORIGIN = "https://klub.kriptovadasz.hu"
FEED_URL = ORIGIN + "/tartalmak"
SCOPE = "club"
_ARTICLE_URL = re.compile(re.escape(ORIGIN) + r"/c/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+")
_MAX_TEXT_CHARS = 48_000


class ClubUnavailable(Exception):
    """The feed or a full article could not be collected reliably."""


def is_article_url(url: str) -> bool:
    """Return whether a URL is a canonical, same-origin Klub article."""
    return _ARTICLE_URL.fullmatch(url) is not None


def article_links(links: Sequence[str]) -> list[str]:
    """Validate the article cards in feed order, excluding non-post tools."""
    articles: dict[str, None] = {}
    for url in links:
        if is_article_url(url):
            articles[url] = None
        elif url.startswith(ORIGIN + "/c/"):
            path = urlsplit(url).path.removeprefix("/c/")
            if "/" in path.rstrip("/"):
                raise ClubUnavailable("noncanonical article URL in feed")
    return list(articles)


def collect(
    after_url: str,
    known_ids_lookup: Callable[[Sequence[str]], set[str]],
    *,
    email: str,
    password: str,
) -> CollectResult:
    """Read newer articles and propose a cursor for the caller to commit after delivery."""
    if not is_article_url(after_url):
        logger.error("club collection failed: invalid checkpoint")
        return CollectResult(failed=True)

    from digest.club_browser import open_club

    try:
        with open_club(email, password) as reader:
            urls = article_links(reader.links())
            if after_url not in urls:
                logger.error("club collection failed: checkpoint missing from article feed")
                return CollectResult(failed=True)

            candidates = {
                "club:" + url.removeprefix(ORIGIN): url for url in urls[: urls.index(after_url)]
            }
            known = known_ids_lookup(list(candidates)) if candidates else set()
            fetched_at = datetime.now(UTC).isoformat()
            items = []
            for source_id, url in candidates.items():
                if source_id in known:
                    continue
                title, body = reader.article(url)
                title, body = title.strip(), body.strip()
                if not title or not body:
                    logger.error("club collection failed: article title or body missing")
                    return CollectResult(failed=True)
                items.append(
                    Item(
                        source="patreon",
                        source_id=source_id,
                        chat_id=None,
                        author=None,
                        chat_title="KriptoVadász Klub",
                        text=f"{title}\n\n{body}"[:_MAX_TEXT_CHARS],
                        url=url,
                        fetched_at=fetched_at,
                    )
                )
    except ClubUnavailable:
        logger.error("club collection failed: browser could not read the feed or article")
        return CollectResult(failed=True)

    return CollectResult(items=items, cursor_updates={("patreon", SCOPE): urls[0]})
