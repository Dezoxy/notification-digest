"""Run a synthetic Linux browser check or read the Club mail marker without delivery."""

from __future__ import annotations

import argparse
import sys

from digest.club_browser import LOGIN_URL, _ClubReader, _page, _sign_in, open_club
from digest.club_trigger import ClubTriggerError, pending_generation
from digest.collectors.club import FEED_URL, ORIGIN, ClubUnavailable, article_links
from digest.config import ConfigError, club_login_settings, club_start_url, club_trigger_settings


def smoke() -> None:
    """Intercept every request, including requests to the synthetic article."""
    if sys.platform != "linux":
        raise ClubUnavailable("Run --smoke in the Linux club image.")
    newest = ORIGIN + "/c/bitcoin/new"
    previous = ORIGIN + "/c/bitcoin/old"
    pages = {
        LOGIN_URL: """
        <label>Email address<input type="email"></label>
        <input type="password" hidden>
        <button onclick="const field=document.querySelector('[type=password]');
        if(field.hidden) field.hidden=false; else location.href='https://klub.kriptovadasz.hu/'">
        Continue</button>""",
        ORIGIN + "/": "<main>Signed in</main>",
        FEED_URL: """
        <section id="kva-out">
          <a href="/tool">Simulator</a>
          <a href="/c/bitcoin/new">Short teaser</a>
          <a href="/c/bitcoin/old">Old post</a>
        </section>""",
        newest: """
        <main>
          <h1>New post</h1>
          <div class="tiptap ProseMirror" contenteditable="false">
            <p>First paragraph.</p><p>Final paragraph.</p>
          </div>
          <div class="tiptap ProseMirror" contenteditable="true">Comment draft</div>
        </main>""",
    }
    visits = []

    def fixture(route):
        url = route.request.url
        if url in pages:
            visits.append(url)
            route.fulfill(status=200, content_type="text/html", body=pages[url])
        else:
            route.abort()

    with _page() as page:
        page.context.route("**/*", fixture)
        _sign_in(page, "test@example.test", "synthetic")
        reader = _ClubReader(page)
        if article_links(reader.links()) != [newest, previous]:
            raise ClubUnavailable("Synthetic feed failed.")
        title, body = reader.article(newest)
        if (title, " ".join(body.split())) != ("New post", "First paragraph. Final paragraph."):
            raise ClubUnavailable("Synthetic article failed.")
        if visits != [LOGIN_URL, ORIGIN + "/", FEED_URL, newest]:
            raise ClubUnavailable("Unexpected navigation.")


def check_member() -> None:
    """Read the latest article and optionally verify the cutover anchor, with no writes."""
    email, password = club_login_settings()
    checkpoint = club_start_url()
    if not email or not password:
        raise ConfigError("Set CLUB_LOGIN_EMAIL and CLUB_LOGIN_PASSWORD.")
    with open_club(email, password) as reader:
        links = article_links(reader.links())
        if not links:
            raise ClubUnavailable("Club feed has no articles.")
        if checkpoint and checkpoint not in links:
            raise ClubUnavailable("Club checkpoint is missing.")
        _, body = reader.article(links[0])
        if not body.strip():
            raise ClubUnavailable("Club article body is empty.")
        print(f"Club member OK. Feed articles: {len(links)}. Latest body characters: {len(body)}.")
        if checkpoint:
            print(f"Articles newer than the checkpoint: {links.index(checkpoint)}.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    checks = parser.add_mutually_exclusive_group(required=True)
    checks.add_argument("--smoke", action="store_true", help="use synthetic pages only")
    checks.add_argument("--pending", action="store_true", help="read the marker without ACK")
    checks.add_argument("--member", action="store_true", help="read one article without delivery")
    args = parser.parse_args(argv)
    try:
        if args.smoke:
            smoke()
            print("Club browser OK. Synthetic feed and article passed.")
        elif args.member:
            check_member()
        else:
            origin, token = club_trigger_settings()
            if not origin:
                raise ConfigError("Set CLUB_TRIGGER_URL and CLUB_TRIGGER_TOKEN.")
            generation = pending_generation(origin, token)
            print("Club marker OK. Pending generation:", generation or "none")
    except (ClubTriggerError, ClubUnavailable, ConfigError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
