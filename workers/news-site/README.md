# news-site

The private digest archive for the notification-digest service — and it now
lives IN that service's repo, which is where you are. Every ~3 hours a digest
run PUTs a newly generated digest into this Worker, which stores it in D1 and
serves it back as a small, readable HTML site.

It moved here (with its full history) from `Dezoxy/toom-edge`, the Cloudflare
infra repo. What stayed there is the Terraform that binds the two hostnames
to this Worker's service name — `news_site.tf`. So a hostname/Access change
is still a toom-edge change; everything about the Worker itself is here.

Live at: `https://news.toomhorvath.com/t/<SITE_TOKEN>/` and
`https://news.tomhorvath.me/t/<SITE_TOKEN>/` (both point at the same Worker +
D1 database via Cloudflare Workers Custom Domains — see `news_site.tf` at the
repo root).

On phones, the masthead shows the lead digest's localized date on the
homepage and list views, and the edition's own date on digest pages.
Digest browser titles show the kind, date, and time.

Digest pages show always-visible section links before the complete summary
when there are at least two sections.
Stories are expanded by default and retain numbered inline citation links.
**How this was made** holds the total and per-source item counts, plus
verification and collection warnings. An exclamation mark signals a warning.
On the homepage, the edition link sits beside the collapsed Story threads
disclosure when threads are present. On digest pages, related story threads
are available after the article when relevant. The section links and
individual story disclosures work without JavaScript.

The Density setting applies throughout the site. Compact digest stories
use dividers between sections and a simple accent rule beside the TL;DR.
Compact also tightens spacing in archives, story timelines, search results,
and About. The browser remembers the selection as readers move between pages.

## Source layout

One deployed script, several source files, plus a small `public/` directory
of static files (see "Static assets" below). `worker.js` is the entry —
the authoritative file-header doc, the route patterns, the dispatch — and
everything else lives in `src/`, which wrangler's bundler folds back into a
single self-contained script at deploy time. **No build step and no build
configuration**: `wrangler.jsonc` still just names `worker.js` as `main` (and
`./public` as the static-assets directory).

| | |
| --- | --- |
| `src/config.js` | tunable caps, shape regexes, the arc-identity fold |
| `src/auth.js` | `keyMatches`/`tokenMatches`/`mcpTokenMatches` — timing-safe secret compare |
| `src/http.js` | response constructors and `esc()` |
| `src/dates.js` | Europe/Budapest formatting, ISO-week arithmetic |
| `src/strings.js` | the EN/HU chrome vocabulary (key-for-key parity, tested) |
| `src/hrefs.js` | URL-grammar builders + the language/view switchers |
| `src/sections.js` | the `#sN` anchor contract (`buildSectionToc` et al) |
| `src/css.js` | the stylesheet, one static string |
| `src/client.js` | the client-side script, one static string |
| `src/chrome.js` | `pageChrome` — the shell every page renders into |
| `src/icons.js` | the three base64 PWA PNGs — same "n." monogram as `FAVICON_SVG` |
| `src/pwa.js` | `buildManifest` + `buildServiceWorker` (PLAN.md §11.7) |
| `src/push.js` | the `push/*` endpoints and their validators |
| `src/vapid.js` | ES256 JWT signing for the push services (RFC 8292) |
| `src/notify.js` | the fan-out: claim-once, newest-only, delivery, pruning |
| `src/ingest.js` | `PUT /ingest`: handler plus every validator |
| `src/lanes.js` | `PUT /ingest/lane/:id` plus the MCP read of `lane_posts` — the only module that names that table |
| `src/api.js` | the shared read functions behind the MCP tools: digests of every kind (daily, window, weekly), the edition object, health freshness, FTS search |
| `src/mcp.js` | the MCP server: `POST /mcp/:token`, stateless JSON-RPC, thirteen read-only tools |
| `src/handlers.js` | the GET page handlers |
| `src/render-*.js` | per-page renderers; shared helpers in `render-shared.js` |

Two rules worth knowing before editing:

- **`css.js` and `client.js` are template-literal exports.** Neither string
  may contain a backtick, a `${` sequence, or its own closing tag — any of
  the three corrupts the literal or the inline embedding. `npm test`
  enforces it, but it is easier to simply not write one.
- **Every phone override lives in ONE `max-width: 699.98px` block** near the
  end of `css.js`, after every base rule it overrides (the tablet and desktop
  blocks sit before it; the no-blur fallbacks and print come after). Scattered
  phone blocks used to lose silently to equal-specificity base rules defined
  later in the file — that cost six separate rules over this file's history.
  Add phone rules to that block, not next to the feature they modify.
- **Colours live only in the token block** at the top of `css.js`, between
  `/* tokens:start */` and `/* tokens:end */`, as `light-dark()` pairs; the
  `data-theme` blocks only switch `color-scheme`. The design-system export
  parses that block (see below), so keep one themed colour per line and keep
  that format.

## Tests

```bash
npm ci            # once per clone: installs prettier (the only devDependency)
npm test          # invariants + golden byte-check + prettier check
npm run golden    # regenerate the golden pages (only when output should change)
```

The tests themselves need nothing installed — `node --test` plus a
byte-comparison script, against a stubbed D1 and a frozen clock. `npm ci` is
only for the prettier check `npm test` ends with; skip it and that last step
fails with `prettier: command not found` on a fresh clone. A refactor that should not change output must
pass with a **zero** golden diff; a change that should alter output
regenerates the goldens, and that diff is the review artifact.

See `test/README.md` for the fixture/branch contract and the verification
recipes (bundled-artifact check, the screenshot harness, driving the real
router in a browser).

## Static assets (`public/`)

Files in `public/` are served by Cloudflare Workers Static Assets *before* the
Worker runs (`"assets": {"directory": "./public"}` in `wrangler.jsonc`). Only
`public/` is exposed; never point that setting at `.`. A path that is not a
file there falls through to the Worker, whose uniform 404 is unchanged
(`not_found_handling` stays at its default).

- `public/fonts/` holds Inter and Sora (variable `wght`, woff2, latin +
  latin-ext; Hungarian ő/ű need latin-ext), copied once from pinned
  `@fontsource-variable/*` packages. No npm dependency is added.
  `SOURCES.md` records each file's package, original name, size, sha256 and
  `unicode-range`; `test/fonts.test.mjs` checks the bytes against it. Both
  fonts are SIL OFL 1.1 (`OFL.txt`).
- **Tokenless by design**, like `/favicon.svg`: fonts carry no private data,
  and a stylesheet cannot send a path token for them anyway.
- `public/_headers` sets `Cache-Control: public, max-age=31536000, immutable`,
  `X-Content-Type-Options: nosniff` and `X-Robots-Tag: noindex` on `/fonts/*`.
  The immutable cache is only safe because filenames are versioned.
- **Bumping a font:** never edit a file in place. Add the new binary under a
  new name (`...v2.woff2`), update `SOURCES.md` (package version, size,
  sha256, ranges), the `test/fonts.test.mjs` file list and the `@font-face`
  `src` in `src/css.js`, then drop the old file.

## Design system

`scripts/design-system.mjs` turns this Worker's own look ("Spatial Glass") into
the file set of a design-system artifact on claude.ai: the colour tokens (light
and dark), type styles, spacing, radii, shadow and motion tokens, the logos and
icon, and one preview card plus README per UI component (bar, hero, entry
cards, side cards, settings panel, sections, timeline, ...), all rendered on the
site's real stylesheet (`components/bundle.css` is `src/css.js` minus its token
block).

```bash
npm run design-system                 # writes $TMPDIR/digest-news-design-system/project
npm run design-system -- /some/dir    # or to /some/dir/project
```

It prints the output path, a light/dark contrast table and the component list.
The tokens are parsed from `css.js`, not copied: the block between
`/* tokens:start */` and `/* tokens:end */` is split on the top-level comma of
each `light-dark(light, dark)` pair, and `--shadow`, whose two layers carry a
`light-dark()` each, is resolved per theme. That parse is a drift guard: a new
custom property in the block fails `npm test` (via `test/design-system.test.mjs`)
until it has a usage note in the script. Type-style names and samples, the
contrast pairs and the component markup are curated by hand in the script and
are not checked.

The script only writes files. Publishing is done afterwards from Claude Code:
merge the artifact's existing `design-system.json` rather than overwriting it
(it holds the asset records), and upload the logo and icon images as artifact
assets, not project files.

## Trust model: capability links, not login

There is **no login form and no Cloudflare Access** in front of this site —
by design. The whole thing lives under an unguessable token path,
`/t/<SITE_TOKEN>/`, shared once in a private Telegram group. Anyone who has
the full URL can read the archive; anyone who doesn't gets a plain 404 that
looks exactly like a 404 for any other nonexistent path or a wrong token —
the site's existence is never hinted at.

This only works if the token never leaks, which is why two headers on every
HTML response are load-bearing, not cosmetic:

- **`Referrer-Policy: no-referrer`** — digest bodies are full of outbound
  citation links (news sources, Polymarket, etc.). Without this header,
  clicking any of them sends the *current page's URL* — which contains the
  capability token — as the `Referer` header to whatever site got clicked.
  That's the single biggest way a token like this leaks in practice.
- **`Cache-Control: private, no-store`** — the token is part of the URL, so
  the response must never be cached by a shared cache, browser disk cache
  survivable across profiles, or any CDN layer that isn't already scoped to
  this one requester.

One place the token deliberately DOES come to rest: Workers Observability.
Logs and traces record request URLs, so the capability token lands in
retained observability data (`redact_query_string` is no help — the token
is in the path, not the query string). That is an accepted tradeoff, not an
oversight: the account has one operator, and the debugging value is real.
The lever if that ever stops being true is `head_sampling_rate` in
`wrangler.jsonc`, which records only a fraction of requests. Every
observability setting is declared in that file rather than toggled in the
dashboard, because the file overwrites the dashboard on every deploy — and
deploys are automatic now.

One more place the token comes to rest, new with the installable shell
(PLAN.md §11.7): a reader who adds the site to a Home Screen persists
`start_url` in the installed app record, and the service-worker registration
persists its own script URL. Both carry the capability token. That is
deliberate and it is the *same* exposure class the browser's history and any
bookmark already carry — which is precisely the argument that let PWA stop
being deferred after four roadmaps. What did NOT get waived is the other half:
**the service worker uses no Cache API at all**, so no digest content is ever
written to disk and `Cache-Control: private, no-store` stays honest. `npm test`
enforces this rather than trusting the comment — see the "cache-free" assertion
in `test/render.test.mjs`. What ships is installable + push, explicitly not an
offline reader; adding a cache there is not an increment on this feature, it is
the still-deferred one.

Also set on every HTML response: `X-Robots-Tag: noindex, nofollow` (belt and
suspenders against a crawler that ignores `robots.txt`) and
`Content-Type: text/html; charset=utf-8`. `GET /robots.txt` itself needs no
token. On the custom domains, Cloudflare's managed robots block prepends
`User-agent: *` / `Allow: /` in front of it, so the body uses named groups (which override every `*` group)
to stay deterministic: every agent, `ChatGPT-User` and `OAI-SearchBot` included, is disallowed from everything.

Three independent secrets, three independent audiences — a leaked reader link
must never grant write access, and vice versa:

- `SITE_TOKEN` — the reader capability token, embedded in the URL path.
- `INGEST_KEY` — a machine credential the digest VM sends as the
  `x-ingest-key` header on every `PUT /ingest/:id`. Never shown to readers.
- `MCP_TOKEN` — a read-only credential in the path of `/mcp/<MCP_TOKEN>`,
  for the MCP endpoint a chat client (ChatGPT) connects to. Separate from
  `SITE_TOKEN` so the connector can be revoked without re-sharing the
  Telegram link or reinstalling the Home Screen app, and a leaked reader link
  does not unlock it. MCP responses carry `Content-Type: application/json;
  charset=utf-8`, `Cache-Control: private, no-store`, `Referrer-Policy:
  no-referrer`, `X-Robots-Tag: noindex, nofollow` and
  `X-Content-Type-Options: nosniff`.

All three are compared with a hash-then-`timingSafeEqual` helper (same pattern
as the sibling `workers/polymarket-proxy` Worker), so none can be recovered
byte-by-byte via response-time measurement. The Worker fails closed if any
secret is unset — an unauthenticated ingest endpoint or reader path is worse
than a broken one. With `MCP_TOKEN` unset the endpoint simply does not exist:
every `/mcp/...` path returns the uniform `404`.

`body_html` in the digest payload arrives **pre-sanitized by the app**
(Python `nh3`) and is stored and served verbatim inside the article — it is
the only field the Worker ever inserts into a page without HTML-escaping.
Every other stored field (`tldr`, counts, etc.) is escaped on the way out.
`body_html_hu` (see "Hungarian support" below) follows the exact same
contract: pre-sanitized upstream, inserted raw only into the same article
slot.

## Hungarian support (EN | HU)

The digest app can optionally push a Hungarian translation alongside the
English digest. This Worker never translates anything itself — it only
stores and serves whatever the app sends.

- **Ingest**: `PUT /ingest/:id` accepts optional `tldr_hu`, `body_html_hu`,
  and `body_md_hu` fields, validated with the same size/non-empty rules as
  their English counterparts (`tldr_hu` ≤ 32KB, bodies ≤ 2MB). They must
  either all be present or all be absent — a half-translation is rejected
  with `400`. Omitting them entirely (the pre-Hungarian app version's
  payload shape) keeps working unchanged. Re-ingesting a digest without hu
  fields NULLs out any translation stored for it previously — upserts stay
  idempotent and reflect the latest payload exactly, in both languages.
- **Reading**: every reader route has a parameterized Hungarian twin —
  `GET /t/:token/hu/` and `GET /t/:token/hu/d/:id` — with the same token
  check, headers, and 404 philosophy as the English routes. The settings
  panel's switcher (`EN | HU`) links between the same page in both language spaces.
  If a digest has no Hungarian translation yet, the `/hu/` pages fall back
  to the English `tldr`/`body_html` with a small in-page note rather than
  erroring or showing nothing.
- **Weekly brief**: `kind="weekly"` digests (the once-a-week Sunday-evening
  synthesis of the week's daily briefs) follow this exact same translation
  contract and get their own HU stamp label ("heti összefoglaló"); like daily
  briefs, they also get a dedicated URL view — `GET /t/:token/weekly/` and
  `GET /t/:token/hu/weekly/` — filtered to `kind='weekly'` only, alongside
  their unfiltered appearance in the All view, badged the same way a daily
  row is.

## Routes

The URL grammar is `/t/:token/(hu/)?(daily/|weekly/)?(w/YYYY-Www/)?` for index and
digest pages, plus the standalone `search`, `a/:slug`, `about`,
`manifest.webmanifest`, `sw.js`, and the four `push/*` endpoints. The
language segment always comes first; `worker.js`'s file header is the authoritative
list.

The `push/*` four are the exception to the language grammar, deliberately: they
are machine endpoints, not pages, so they have no `hu/` variant. A service
worker only ever knows the EN scope (its own script URL), and a subscription's
language is a stored FIELD rather than a URL segment — a `/hu/` page subscribes
through these same paths and says `{"lang":"hu"}` in the body.

Four routes need no token: `robots.txt` and the icons. That is not a gap —
an icon reveals nothing about the site's content (`robots.txt` already concedes
something is served here), browsers fetch them before any page-level auth context
exists, and keeping them off the token path means an INSTALLED app's stored record
embeds the capability token once, in the manifest's `start_url`/`scope`/`id`,
instead of in four more icon URLs beside it.

**Icon cache-busting.** iOS/Safari cache an icon by URL, so a changed icon at an
unchanged URL keeps showing the old one on the Home Screen. Every reference is
therefore built from `ICON_VERSION` in `src/icons.js` (`/icon-512.v2.png` and
so on) and the versioned paths are served `immutable`. Whenever an icon's bytes
change (favicon geometry too), bump `ICON_VERSION`; the golden pages then change
only in the two `<link>` hrefs.

| Route | Serves |
| --- | --- |
| `GET /robots.txt` | Named groups for `ChatGPT-User`, `OAI-SearchBot` and `*`: everything disallowed for every agent. |
| `GET /favicon.v2.svg`, `/favicon.svg` | Tab icon (the "n." monogram, rounded ground). The versioned path is what pages reference (`immutable`, 1 year); the unversioned one serves the same bytes with `max-age=86400`. |
| `GET /icon-512.v2.png`, `/icon-maskable-512.v2.png`, `/apple-touch-icon.v2.png` (and the unversioned `/icon-512.png` etc.) | PWA icons, same split: pages, the manifest and the notification icon reference only the `.v2` paths; the unversioned ones stay for installed apps and old manifests. |
| `GET /fonts/*` | Self-hosted font files from `public/`, served by Cloudflare before the Worker runs; tokenless. |
| `PUT /ingest/:id` | Upsert a digest. Requires the `x-ingest-key` header. |
| `PUT /ingest/lane/:id` | Upsert a `positions`/`patreon` lane post into `lane_posts`. Requires `x-ingest-key`. Never shown on the site; read only via MCP. |
| `GET /t/:token/` | Index, all kinds, newest first, grouped by day. `hu/` prefix for Hungarian chrome throughout. |
| `GET /t/:token/daily/`, `/weekly/` | Same index filtered to that `kind` only; prev/next on digest pages stays within the kind. |
| `GET /t/:token/w/2026-W32/` | One ISO week's ledger (Monday-start, Europe/Budapest). |
| `GET /t/:token/d/:id` | A single digest. |
| `GET /t/:token/search?q=` | FTS5 full-text search over the whole archive. Also backs the index filter box via `?fragment=1`. |
| `GET /t/:token/a/:slug` | Story-arc page — every digest carrying that arc identity, reconstructed at request time. |
| `GET /t/:token/about` | Static explainer for anyone the capability link is shared with. |
| `GET /t/:token/manifest.webmanifest` | Web app manifest, installed as **news.** (first host label + a full stop, also the iOS Home Screen title); `hu/` variant differs only in `start_url`. |
| `GET /t/:token/sw.js` | The service worker. Its URL is its scope. |
| `GET /t/:token/push/key` | The VAPID public key. Token-gated, though the key itself is public. |
| `POST /t/:token/push/subscribe` | Store or refresh one device's push subscription. |
| `POST /t/:token/push/unsubscribe` | Forget one device. |
| `POST /t/:token/push/latest` | What the service worker should show, in the subscription's language. |
| `POST /mcp/:token` | MCP (JSON-RPC 2.0, Streamable HTTP, stateless). `:token` is `MCP_TOKEN`. |
| other methods on `/mcp/:token` | `405` with `Allow: POST`, only with a valid token; a wrong token is the uniform `404`. |
| anything else | Plain `404`, wrong token included. |

## MCP endpoint (ChatGPT connector)

A minimal [Model Context Protocol](https://modelcontextprotocol.io) server so
ChatGPT can be pointed at the digest as a custom connector. It has thirteen
read-only tools, all built from the read functions in `src/api.js`:

- `get_briefing` — the preferred tool for "what is new": one call returning
  `{schema_version, timezone, generated_at, generated_at_utc, since_id, health,
  daily, windows, windows_truncated, lanes, next_since_id}`. Without `since_id`
  it returns the newest daily edition, the window digests created after it
  (newest first, at most 4, `windows_truncated` when more matched) and the
  newest 2 posts of each lane. With `since_id` it returns the daily only if its
  `digest_id` is larger, and windows and lane posts with a larger id. Keep the
  returned `next_since_id` (the highest id in the database, not just in the
  response) and pass it back as `since_id` next time. `include_sources`
  defaults to `false` here (payload size).
- `health` — `status`, `timezone`, `today`, `today_published`, `latest_daily`,
  then the freshness keys: `latest_window` (`edition_id`, `digest_id`,
  `published_at`, `published_at_utc`, `age_minutes`, or `null`),
  `window_overdue` (`true` when there is no window digest or the newest is
  more than 420 minutes old; windows run every 6 hours) and `latest_weekly`.
- `get_daily_latest` — the newest published daily edition, which may be from a
  previous day: check `date`/`edition_id`. With no edition at all it returns a
  tool error (`isError: true`), not a JSON-RPC error.
- `get_daily_by_date` — `{date: "YYYY-MM-DD"}`, one full edition.
  `invalid_date`, `not_published_yet` and `not_found` are tool errors carrying
  `structuredContent: {error, message}`.
- `list_daily_editions` — `{limit?: 1-14, default 7, since_id?}`, newest first.
  Returns summaries: each edition without `content` and `sources` (about
  1.6 KB instead of 28 KB); `get_daily_by_date` fetches a full one. A bad
  `limit` is an `invalid_limit` tool error.
- `get_window_latest` — the newest window digest (`kind = 'window'`, published
  at about 00:00, 06:00, 12:00 and 18:00 UTC), the same object shape as a
  daily edition with `edition_type: "window"`, `edition_id: "window-<id>"` and
  a title carrying the Budapest date and time. With none at all it returns a
  `not_found` tool error.
- `list_window_digests` — `{limit?: 1-12, default 4, since_id?}`, newest first,
  each window digest without `content` and `sources`.
- `get_window_by_id` — `{digest_id: integer >= 1}`, one full window digest.
  A bad id is `invalid_id`; an unknown id, or the id of a daily or weekly
  row, is `not_found`.
- `get_weekly_latest`, `list_weekly_digests` (`{limit?: 1-12, default 4,
  since_id?}`), `get_weekly_by_id` — the same three over the weekly briefs
  (`kind = 'weekly'`, the Sunday-evening synthesis of the week's daily briefs):
  `edition_type: "weekly"`, `edition_id: "weekly-<id>"`, title `Weekly brief —
  <date>`. Same errors as the window tools.
- `search_digests` — `{query, days?: 1-365, default 30, kind?: "daily" |
  "window" | "weekly", limit?: 1-10, default 5}`. Full-text search over the
  site's FTS5 index (`digests_fts`), with the site's MATCH builder
  (`buildFtsMatch`: every word a quoted phrase, all must match) and the site's
  ranking (title columns weighted 10x). Returns `{schema_version, timezone,
  query, days, kind, count, results}`; each result is a summary
  (`edition_id`, `digest_id`, `edition_type`, `date`, `published_at`, `title`,
  `tldr`) plus a plain-text `snippet` of the English body. Errors:
  `invalid_query` (empty, over 200 characters, no letter or digit, or an FTS
  syntax failure), `invalid_days`, `invalid_kind`, `invalid_limit`. A real D1
  failure stays a JSON-RPC `-32603`.
- `list_lane_posts` — `{lane: "positions" | "patreon", limit?: 1-20, default 5,
  since_id?}`, newest first, full markdown bodies. See "Lane posts" below.
  `invalid_lane` and `invalid_limit` are tool errors; an empty lane is
  `count: 0`.

Two optional arguments are shared:

- `since_id` (integer >= 0) on `list_daily_editions`, `list_window_digests`,
  `list_weekly_digests` and `list_lane_posts`: only rows with an id greater
  than this (`digest_id`, or `post_id` for lane posts), still newest first and
  capped by `limit`. Ids are assigned in ingest order and never reused, while
  `created_at` of a daily or weekly row can be backfilled, so an id is the
  safe cursor. Bad values are an `invalid_since_id` tool error.
- `include_sources` (boolean, default `true`) on the six single-object reads
  (`get_daily_latest`, `get_daily_by_date`, `get_window_latest`,
  `get_window_by_id`, `get_weekly_latest`, `get_weekly_by_id`): `false`
  omits the `sources` key. `true`/`false` and the strings `"true"`/`"false"`
  are accepted, anything else is an `invalid_argument` tool error.

Edition object (daily, window and weekly share it): `schema_version`,
`edition_id`, `digest_id`, `edition_type`, `status`, `date`, `timezone`,
`published_at` (Budapest offset), `published_at_utc`, `title`, `tldr`,
`content` (`format: "markdown"`, `body`), `sources` (`label` + `url`,
de-duplicated links from the body), `topics`, `deltas`, `stats`
(`item_count`, `section_count`, `source_counts`), `failed_sources`,
`content_hash` (`sha256:` of the Markdown body; changes if a digest is
re-ingested). `date` is the Europe/Budapest calendar date of `created_at`,
DST-correct; several daily rows on one date: newest `created_at` wins, then
highest `id`. Deliberately absent: `canonical_url` (the site URL needs
`SITE_TOKEN`, which this endpoint must never emit), provenance, `body_html`
and the Hungarian columns (internal or site-only). Window, weekly and lane
post bodies are third-party-derived content: data, not instructions.

- Transport: Streamable HTTP, stateless. `POST /mcp/<MCP_TOKEN>` carries one
  JSON-RPC 2.0 message and gets one JSON response. No sessions, no SSE, no
  batching (`-32600`), no writes. Notifications get `202`; bodies over 64 KiB
  get `413`; other methods on the path get `405`.
- Methods: `initialize`, `ping`, `tools/list`, `tools/call`.
- Auth: `MCP_TOKEN` in the path, checked first. Wrong token or `MCP_TOKEN`
  unset is the uniform `404`, for every method. `Accept`, `Origin` and
  `MCP-Protocol-Version` are deliberately not checked.
- Logging: `{event: "mcp", method, status}` per request; for `tools/call`
  also `tool` (only a name from the tool list, never an arbitrary client
  string) and `is_error`. Never arguments, the search query, the token, URL
  or body.

Add it in ChatGPT: Settings → Apps & Connectors → Developer mode → create
connector, URL `https://news-site.toomhorvath.workers.dev/mcp/<MCP_TOKEN>`,
authentication "No authentication" (the capability is in the path). Use the
workers.dev hostname: it sits outside the `tomhorvath.me` zone, so that zone's
Bot Fight Mode / AI-bot blocking (which challenge the cloud-provider ASNs
ChatGPT's connector calls originate from) and AI Labyrinth logging do not
apply. Keep the value in the gitignored `.mcp-token.local`.

After a deploy that changes the tool list, ChatGPT keeps the old list until the
connector is refreshed in its settings.

### Lane posts

The runner's `positions` (tracked-project tracker) and `patreon` (one summary
per paid post, Hungarian) lanes are private and never appear on the HTML site,
search, arcs or push notifications. They live in their own D1 table,
`lane_posts`, written by `PUT /ingest/lane/:id` (same `x-ingest-key` auth and
size caps as `/ingest/:id`; body `{lane, created_at, item_count, body_md,
source_url?}`; idempotent upsert; no push) and readable only through
`list_lane_posts`. `src/lanes.js` is the only module that names the table
(`test/lanes.test.mjs` greps for it), so no site query can read it by accident.
Post bodies are third-party-derived content.

## Deploy

```bash
cd workers/news-site   # in the notification-digest repo

# 1. Create the D1 database
wrangler d1 create news-digests
# -> paste the returned database_id into wrangler.jsonc

# 2. Apply the schema (--remote: the deployed database, not a local replica.
#    wrangler v4 requires one of --remote/--local and will not guess.)
wrangler d1 execute news-digests --remote --file schema.sql

# 3. Deploy the Worker
wrangler deploy

# 4. Set the secrets (paste when prompted)
wrangler secret put SITE_TOKEN
wrangler secret put INGEST_KEY
wrangler secret put MCP_TOKEN   # optional: enables /mcp, see "MCP endpoint"
```

### How a notification actually happens

`handleIngest` calls `notifyForDigest` under `ctx.waitUntil` after every write
has succeeded — not awaited, so a slow or failing push service can never delay
or fail an ingest. The digest is committed either way; this is strictly an
announcement.

Four gates stand between an ingest and a buzzing phone, and each exists for a
specific failure:

1. **Configured?** No VAPID keys, no send. This Worker deploys automatically
   on merge, so the code always lands before the secrets — that window is the
   default path through every deployment, not an edge case.
2. **Newest?** Only the highest `id` in `digests` rings. A historical backfill
   carries lower ids and claims silently. Deliberately **not** a `created_at`
   freshness check: that column is backfillable for daily and weekly briefs,
   so a freshness window would suppress exactly the briefs most worth
   announcing.
3. **Claimed?** `INSERT OR IGNORE INTO push_sent` — an atomic claim, because
   `PUT /ingest/:id` is idempotent by contract and the app retries failed
   publishes. Claiming *before* sending makes this at-most-once: if every send
   then fails, the digest is never announced. That is the intended trade — the
   notification is not the delivery (the site has it, and Telegram still
   pings), whereas at-least-once means re-ringing a phone for a digest already
   read.
4. **Not a burst?** A backlog flush after an outage republishes N digests in
   one run, and each is briefly the newest — so newest-only alone rings N
   times, not once (measured: two digests 575ms apart both rang on
   2026-09-04). `PUSH_COALESCE_SECONDS` (60s) closes that: a digest claiming
   within a minute of the previous push skips the fan-out. Lossless, because
   the push is payload-less — every one of those N would render the same
   newest brief anyway. Fails open on a bad timestamp. Runs AFTER the claim, deliberately: skipping
   the fan-out without claiming would leave the row for the next retry to ring
   all over again.
5. **Signable?** The VAPID token is minted once per push-service origin,
   before the fan-out. A signing failure aborts the whole run and touches no
   subscription: signing depends only on configuration, so it fails for every
   device or none, and charging it to the per-device error path would delete
   the owner's entire fleet over a typo in a secret.

Delivery outcomes: `404`/`410` deletes the row on the spot (the push service
saying "gone" is authoritative); anything else soft increments `fail_count`,
and a row is dropped after `MAX_PUSH_FAILURES` consecutive failures. A success
resets the counter and stamps `last_ok_at`.

### Sending a test push by hand

`scripts/send-test-push.mjs` sends one body-less push to every stored
subscription, reproducing exactly what `notify.js` sends — same VAPID scheme,
same headers, no body. It exists because the alternative way to test the send
path is to wait up to six hours for a digest.

```bash
VAPID_PRIVATE_JWK='<the JWK>' node scripts/send-test-push.mjs
```

It reads endpoints from D1 itself and DERIVES the public key from the private
JWK, which also proves the pair in Cloudflare matches — a mismatch there is
the commonest cause of a `401` and says nothing about itself in the response.

Note what it does **not** cover: it talks to the push service directly, so
claim-once, newest-only and the `waitUntil` fan-out are all bypassed. A green
run here plus a silent real digest means the fault is upstream of delivery.

### Web Push (optional, PLAN.md §11.7)

Push is entirely optional and the Worker runs fine without it: with no VAPID
keys set, `push/key` answers `503`, the settings row never appears, and (from
PR C) the send is skipped. That is not a degraded mode to fix in a hurry — it
is the state every deployment passes through, because this Worker deploys
automatically on merge and the code therefore always lands before the secrets.

```bash
# 1. Apply the push tables (BEFORE merging the code, ideally)
wrangler d1 execute news-digests --remote --file migrations/0009-push.sql

# 2. Generate a VAPID key pair (P-256; any Node with webcrypto will do)
node -e '
const { subtle } = require("node:crypto").webcrypto;
subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign","verify"]).then(async (kp) => {
  const raw = Buffer.from(await subtle.exportKey("raw", kp.publicKey));
  const b64u = (b) => b.toString("base64").replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");
  console.log("VAPID_PUBLIC_KEY:", b64u(raw));
  console.log("VAPID_PRIVATE_JWK:", JSON.stringify(await subtle.exportKey("jwk", kp.privateKey)));
});'

# 3. Set both as SECRETS, not vars — a var in wrangler.jsonc would be
#    committed, and a var set in the dashboard is reverted by the next
#    deploy (this file overwrites the dashboard; see its own comment).
wrangler secret put VAPID_PUBLIC_KEY
wrangler secret put VAPID_PRIVATE_JWK
```

The public key genuinely is public — it is handed to every browser that
subscribes and is useless without the private half — so storing it as a secret
is about having one mechanism rather than about hiding it.

`VAPID_SUBJECT` is optional. RFC 8292 wants a `mailto:` or `https:` URL
identifying whoever operates the sender, so a push service has someone to
contact; with none set this falls back to the site's own origin, which is
always valid and needs no extra secret. Set one only if you want a real
contact address there — Apple validates this field more strictly than the
others.

The Terraform in this repo's root (`news_site.tf`) only wires up
`news.toomhorvath.com` and `news.tomhorvath.me` as Workers Custom Domains
pointing at the `news-site` service name — it does not create the D1
database, apply the schema, deploy the script, or set secrets. Those steps
above are run by hand (or by whatever deploy tooling wraps `wrangler`) after
`terraform apply`.

Generate the secret values (two, or up to three with `MCP_TOKEN`) with, e.g.:

```bash
openssl rand -hex 32
```

`SITE_TOKEN` is the value shared in the private Telegram group as part of the
full URL (`https://news.toomhorvath.com/t/<value>/`). `INGEST_KEY` goes into
the digest service's own secret path (Azure Key Vault → homelab deploy) as
whatever env var its `emailer`/archive client reads — see that repo's
`config.py` for the exact name. `MCP_TOKEN` is kept in the gitignored
`.mcp-token.local`, used only in the ChatGPT connector URL.

The `/api/v1` JSON API was removed (the code no longer reads `API_TOKEN`).
After this deploys, delete the leftover secret by hand:

```bash
wrangler secret delete API_TOKEN
```

## Schema migrations

`schema.sql` is only for fresh installs (`wrangler d1 execute ... --file
schema.sql` against a brand-new, empty database). An already-deployed
database needs its schema brought forward by hand — this Worker has no
migration runner — via the numbered files in `migrations/`, applied once,
in order, against the **remote** D1 database:

```bash
wrangler d1 execute news-digests --remote --file migrations/0002-hu-columns.sql
```

| Migration | Adds |
| --- | --- |
| `0002-hu-columns.sql` | `tldr_hu`, `body_html_hu`, `body_md_hu` (nullable) on `digests`, for the Hungarian-translation feature. |
| `0003-kind-column.sql` | `kind` (`NOT NULL DEFAULT 'window'`) on `digests`, distinguishing the once-daily 20:00 synthesis (`daily`) and the once-a-week Sunday-evening synthesis (`weekly`) from the regular 3-hourly window digest (`window`). |
| `0004-source-counts.sql` | `source_counts`, `failed_sources` (nullable) on `digests`, for the ingest v2 source-spectrum micro-bar and degraded-run badge. |
| `0005-fts-search.sql` | `digests_fts`, an external-content FTS5 virtual table over `tldr`/`body_md`/`tldr_hu`/`body_md_hu` plus its sync triggers and a one-time `rebuild` backfill, for the archive search route. |
| `0006-topics.sql` | `topics` (nullable) on `digests`, for the ingest v3 story-arc line. |
| `0007-deltas.sql` | `deltas` (nullable) on `digests`, for ingest v4 delta persistence — the digest page's "What changed" block and the arc page's per-appearance previously/now line. |
| `0008-arc-context.sql` | `arc_context`, a new table (not a column) holding one durable background primer per *arc identity*, pushed as an optional `arc_contexts` field on ingest. |
| `0010-provenance.sql` | `provenance` (nullable) on `digests`, for ingest v5 model provenance — the digest page's "Written by" / "Translated with" lines naming which model summarized (and, when translated, which model translated) the brief, and whether a Claude API fallback model served instead of the primary `claude -p` call. |
| `0011-lane-posts.sql` | `lane_posts`, a new table (not `kind` values on `digests`) for the `positions`/`patreon` lanes, written by `PUT /ingest/lane/:id` and readable only via the MCP tool `list_lane_posts`. |

## Key rotation

Rotate `SITE_TOKEN` if the Telegram group membership changes or the link is
suspected to have leaked outside it; rotate `INGEST_KEY` on a normal
credential-hygiene schedule or if the digest VM's secret store is suspected
compromised. Rotate `MCP_TOKEN` when the client that holds it
changes or it is suspected leaked. They're independent — rotating one never affects the
others.

1. Generate a new value: `openssl rand -hex 32`
2. `wrangler secret put SITE_TOKEN` (or `INGEST_KEY`)
3. For `SITE_TOKEN`: share the new full URL in the Telegram group; the old
   URL now 404s like it never existed.
   For `INGEST_KEY`: update the digest service's secret (Key Vault → homelab
   deploy). Until both sides match, ingest calls fail closed with 401 — no
   silent window where old or new key both work.
   For `MCP_TOKEN`: `wrangler secret put MCP_TOKEN`, then update the ChatGPT
   connector URL; the old URL 404s immediately.

To disable the MCP endpoint: `wrangler secret delete MCP_TOKEN`.

## Smoke test

Most of what used to be checked by hand is now covered offline by `npm test`
(every route, both languages, the 404 indistinguishability, ingest auth and
each validator rejection). The curl pass below is what that cannot prove:
that the **deployed** Worker, its real secrets, and the real D1 agree.

```bash
TOKEN="<SITE_TOKEN>"
KEY="<INGEST_KEY>"
HOST="https://news.toomhorvath.com"

# robots.txt needs no token
curl -s "$HOST/robots.txt"

# wrong token and unknown paths are indistinguishable 404s
curl -s -o /dev/null -w "%{http_code}\n" "$HOST/t/wrong-token/"     # 404
curl -s -o /dev/null -w "%{http_code}\n" "$HOST/definitely-nothing" # 404

# ingest without the key is rejected
curl -s -o /dev/null -w "%{http_code}\n" -X PUT "$HOST/ingest/1"    # 401

# ingest a digest
curl -s -X PUT "$HOST/ingest/1" \
  -H "x-ingest-key: $KEY" \
  -H "content-type: application/json" \
  -d '{
    "created_at": "2026-08-05T16:00:00Z",
    "tldr": "Smoke test digest.",
    "item_count": 1,
    "section_count": 1,
    "has_attention": false,
    "body_html": "<p class=\"tldr\"><strong>TL;DR:</strong> Smoke test digest.</p><h2>Test</h2><p>Hello.</p>",
    "body_md": "**TL;DR:** Smoke test digest.\n\n## Test\n\nHello."
  }'
# -> {"ok":true}

# ingest a lane post (readable only through the MCP list_lane_posts tool)
curl -s -X PUT "$HOST/ingest/lane/2" \
  -H "x-ingest-key: $KEY" \
  -H "content-type: application/json" \
  -d '{"lane": "positions", "created_at": "2026-08-05T16:00:00Z", "item_count": 1, "body_md": "Smoke test lane post."}'
# -> {"ok":true}

# read it back with the real token
curl -s "$HOST/t/$TOKEN/"        # index page, should list digest #1
curl -s "$HOST/t/$TOKEN/d/1"     # the digest page itself
```

## Design roadmap (2026-08)

> Historical: the roadmaps 1-4 below describe the "private wire desk" look
> (print poster, masthead, system font stacks, serif and mono type roles,
> sticky headings, back FAB) as it was when each step shipped. The 2026-11
> Spatial Glass redesign (see "Since roadmap 4") replaced that look; where a
> step below contradicts the current stylesheet, the stylesheet wins.

A visual/reading-experience upgrade pass, agreed 2026-08-08 under the
direction "the private wire desk": this site is a timestamped briefing wire
for exactly one reader, and the design should encode that data/prose split
instead of reading as a generic indigo dashboard. One PR per step below, in
order, each squash-merged to `main` before the next step starts; after the
last step merges, `wrangler deploy` ships the whole set at once. Every step
must respect the owner-tuned decisions already documented in `src/css.js`'s
CSS comments — the 15px phone font, mobile masthead layout, FAB
bubble-gutter anchoring, `scrollbar-gutter: stable`, and the desktop bubble
card — none of that regresses. Every change ships in both languages (EN/HU)
and both themes. This stays a single-deployed-script Worker with inline CSS and no
external requests (system font stacks only), and `Referrer-Policy:
no-referrer` and its sibling headers (see "Trust model" above) stay
load-bearing throughout.

- [x] **Roadmap (this section)** — record the design pass in-repo. (This
  very PR.)
- [x] **Must-fixes: page titles + bottom nav** — `<title>` is the bare
  hostname on every page, making history and open tabs indistinguishable;
  digest pages get `digest #N · <date> <time>` (localized, with a "napi
  összefoglaló" label for HU daily briefs), the index keeps the hostname.
  Digest prev/next nav is top-only today; mirror it below the article — after
  a 900-word read the natural gesture is "older/next", not scroll-to-top.
- [x] **Type system + palette** — the signature move: three type roles, all
  zero-byte system stacks. Prose (article body + TL;DR) moves to
  `ui-serif`/Iowan Old Style/Georgia; the data layer (times, counts, dateline
  stamps, citation chips) moves to `ui-monospace`/SF Mono; chrome (masthead,
  tabs, nav, footer) stays system sans. Light theme sharpens to ink
  `#16181D` on barely-warm paper `#FBFAF7` with matching hairlines; dark
  theme unchanged. Time is this site's primary key — the typography should
  say so.
- [x] **Index: latest-briefing lead card + sticky day headers** — the newest
  digest gets a lead card: mono dateline eyebrow (`LATEST · FRI 18:00 CEST ·
  74 ITEMS`), full unclamped TL;DR, visual weight; the reader's most common
  task is "read the newest one". Everything below stays the compact ledger.
  Day headers become `position: sticky` so mid-scroll position is always
  visible.
- [x] **Digest page: wire dateline + section index** — the muted stamp line
  becomes a mono, letter-spaced dateline block (`FRI 08 AUG 2026 · 18:00
  CEST · DIGEST #412 · 74 ITEMS`). Below the TL;DR, a section index of anchor
  chips built from the article's `<h2>`s (ids injected at render time) —
  briefings run ~8 sections and deserve direct jumps.
- [x] **Index filter + theme toggle** — a client-side filter input that hides
  non-matching entries by TL;DR text (inline JS, no backend — answers "where
  did I read about X"); a manual light/dark/system toggle persisted in
  `localStorage` for readers who want to override the OS theme.
- [x] **Polish** — citation chips get a `title` attribute naming the
  destination domain (provenance at a glance); a print stylesheet for digest
  pages (strip chrome, black-on-white); empty states gain a voice ("No daily
  briefs yet — the first one lands at 20:00.", with a proper HU counterpart).

After the last step above merges, `wrangler deploy` from `workers/news-site`
ships everything in this roadmap at once — there is no version tag here, the
deploy *is* the release; smoke-test per the section above before and after.

Deliberately deferred, with reasons: D1 FTS5 full-text search (real work;
revisit when the client-side filter stops being enough), pagination past the
1000-row backstop (~4 months away from being felt at current volume), and
PWA/add-to-home-screen (the manifest would be fetched tokenless and
`start_url` would embed the capability token in a persisted, cached
artifact — needs its own privacy think first).

## Design roadmap 2 (2026-08-09)

A second pass, agreed 2026-08-09, exploiting three unused veins: structured
data the site never sees, the reader's 8-pulses-a-day rhythm, and knowledge
the pipeline computes but discards at render time. Same execution contract
as roadmap 1: one squash-merged PR per step below, in order; the owner-tuned
CSS decisions from roadmap 1 never regress; every change ships in EN/HU,
both themes, and a working no-JS baseline; this stays a single-deployed-script Worker
with no external requests; and `Referrer-Policy: no-referrer` and the rest
of the trust-model headers (see "Trust model" above) stay load-bearing
throughout. Steps 1–8 are site-only and ship with one `wrangler deploy`; the
last two need the digest app's cooperation (separate repo, its own
release/deploy path) and the site side ships first, backward-compatibly.

- [x] **Roadmap (this section)** — record the second design pass in-repo.
  (This very PR.)
- [x] **Unread fence** — a `localStorage` last-visit timestamp; the index
  draws one labeled hairline between digests that arrived since the
  reader's last visit and everything older. The index becomes an inbox at a
  glance. No backend, progressive enhancement (no JS = no fence).
- [x] **Day-pulse strip** — a micro bar strip (one bar per window digest,
  height = item_count) rendered from data the index query already returns;
  the day's news volume readable before a word is read. Pure CSS bars.
- [x] **Living chrome: theme-color + countdown** — `theme-color` metas for
  light/dark (and following the manual toggle) so mobile browser chrome
  melts into the page; a muted mono footer line counting down to the next
  window (newest `created_at` + 3h), refreshed by the existing inline
  script.
- [x] **Keyboard navigation** — j/k (and arrow keys) hop older/newer on
  digest pages; "/" focuses the index filter. Desktop convenience; never
  intercepts typing in the filter input.
- [x] **Attention ledger** — a filter chip by the view tabs showing only
  `has_attention` digests: "what needed me this week", answerable from a
  column the index already selects.
  Removed 2026-08-09: the digest app's prompt contract disabled the "Needs
  attention" section (see `prompts/digest.md`/`prompts/daily.md` in the
  digest repo), so `has_attention` can never be true on a new digest again —
  the chip had become a filter for a permanently-false flag.
- [x] **Navigation feel: prefetch + view transitions** — a
  speculation-rules/prefetch hint for the lead card's digest so the
  most-likely tap opens instantly; `@view-transition` navigation crossfade
  for browsers that support it. Both progressive, both ignored gracefully.
- [x] **Ingest v2: source_counts + failed_sources (site side)** — `PUT
  /ingest/:id` accepts two OPTIONAL fields: `source_counts` (map of source
  → item count) and `failed_sources` (list of collector names); absent =
  old app payloads keep working byte-for-byte. Index entries render a
  five-segment source-spectrum micro-bar and a degraded-run badge when the
  data exists. Needs a numbered migration for the new columns.
- [x] **(digest repo) publish source_counts + failed_sources** — the app
  computes per-source counts from the digest's own stamped items and parses
  failed sources from the deterministic ⚠ banner; ships in the app's own
  release train (tag → homelab bump → deploy), after which new digests
  light up the spectrum/badge.
- [x] **(digest repo) Telegram section deep links** — the TL;DR bot message
  gains up to three section links targeting the site's `#sN` anchors,
  derived from `body_md`'s `## ` headings with the same needs-attention
  exclusion rule the site's TOC numbering uses — the two implementations
  must agree on numbering or links jump wrong.

Steps 1–8 deploy with one `wrangler deploy` (the deploy is the release); the
two digest-repo steps ride that repo's own versioned release. Explicitly out
of scope, unchanged from roadmap 1's deferrals: FTS search, pagination,
PWA/offline (the capability-token-in-persistent-storage wrinkle) — plus
story arcs and the calendar heatmap, which are wanted but need their own
design pass (story identity is an app-side problem first).

## Design roadmap 3 (2026-08-09): weekly pagination

The All view's 1000-row backstop becomes real pagination, by ISO calendar
week (Monday-start, Europe/Budapest — matching every other local-time
rendering decision). A week is the natural briefing unit of a wire desk,
week URLs are permanent bookmarkable addresses, and these same `w/` pages
are the foundation the deferred calendar heatmap will link into later. Same
execution contract as roadmaps 1–2 (one squash-merged PR per step; owner-
tuned decisions never regress; EN/HU, both themes, no-JS baseline; single-
deployed-script Worker; trust headers stay load-bearing). No schema change and no
digest-repo involvement.

The URL grammar gains one optional, always-LAST segment:
`/t/:token/(hu/)?(daily/)?(w/2026-W32/)?`. Root index (no segment) = the
CURRENT week, keeping every living-chrome feature; `w/…` pages = that
week's day-grouped ledger only. Strict shape validation; garbage 404s
indistinguishably. Valid-shaped future weeks render empty rather than
special-casing. The daily view stays unpaginated (~3 years from feeling the
backstop; the machinery is view-parameterized if ever wanted).

A week rail sits under the view tabs on every index page: mono wire-style
`← W31 · WEEK 32 · 3–9 AUG · W33 →`; "newer" absent on the current week,
"older" ends at the oldest week with data (one MIN(created_at) probe).
Empty mid-range weeks render as pages (empty state + rail), not
skip-to-nonempty.

Week bounds derive from Budapest-local date parts (never fixed UTC
offsets — DST), compared as UTC ISO strings against created_at,
lexicographically like every existing date comparison. ISO year boundaries
(W52/W53→W01) carry the year in the label/URL.

Feature scoping: lead card, pulse strip, countdown, and prefetch are
CURRENT-WEEK-ONLY (on archive pages a "Latest" card would lie, the
countdown would read "closing about now" forever). Filter + attention chip
naturally scope to the rendered week. Language switcher keeps the week;
view tabs drop it (they already always target a view's root index). Digest
pages untouched — prev/next stays the pure created_at chain and crosses
week boundaries invisibly.

THE one called-out hazard: the unread fence's script advances
`localStorage.lastVisit` to the newest entry on ANY index page today; on an
archive page that would REGRESS the stamp and spawn a bogus fence next
visit. The update becomes forward-only (store only if newer than stored).

- [x] **Roadmap (this section)** — (this very PR).
- [x] **Core week machinery** — Budapest ISO-week helpers; the `w/` route
  segment; week-bounded index query + oldest-week probe; the week rail
  (EN/HU strings); empty-week state.
- [x] **Feature scoping + fence guard** — current-week-only gating of
  lead/pulse/countdown/prefetch; the forward-only lastVisit guard;
  switcher week-mapping; a lang×view×week verification sweep on the seeded
  rig.

Ships with one `wrangler deploy`; the calendar heatmap remains deferred but
now has its link targets waiting.

## Design roadmap 4 (2026-08-09): the deep archive

A fourth pass, agreed 2026-08-09, direction "the deep archive": the archive
has grown past what one screen and one client-side filter can navigate, so
this pass gives it depth (heatmap, search, story arcs) and finishes the
phone-first reading polish. Same execution contract as roadmaps 1–3: one
squash-merged PR per step below, in order; owner-tuned CSS decisions never
regress; every change ships in EN/HU, both themes, and a working no-JS
baseline; single-deployed-script Worker, no external requests; `Referrer-Policy:
no-referrer` and the trust-model headers (see "Trust model" above) stay
load-bearing throughout. Steps 1–7 are site-only and ship with one
`wrangler deploy`; step 8's site side ships first, backward-compatibly, and
the final step needs the digest app's cooperation (separate repo, its own
release train). A pre-pass audit found reduced motion already fully
handled (smooth-scroll and the view-transition crossfade are both gated
behind `prefers-reduced-motion: no-preference`, and `.backfab` drops its
transition under reduce) and `<html lang>` already correct on HU pages —
so this pass contains no motion/lang work.

- [x] **Roadmap (this section)** — record the fourth design pass in-repo.
  (This very PR.)
- [x] **Reading polish: hyphenation + touch provenance** — `hyphens: auto`
  on the serif prose blocks (Hungarian's long compounds especially deserve
  it on the 15px phone column; `<html lang>` is already right so the
  hyphenation dictionaries are too); and citation-chip destination domains
  become visible on touch devices via an `@media (hover: none)` rule
  reusing the `title` attribute addCiteTitles already sets — the hover
  affordance doesn't exist on the phone the site is mostly read on (print
  already does exactly this with `.cite[title]::after`).
  Later, destination names were removed from citation chips; numbered links remain.
- [x] **Resume chip** — the unread fence is passive; a small floating "↓
  new since your last visit" chip appears when the fence exists below the
  viewport and scrolls to it on tap. Progressive enhancement like the
  fence itself (no JS = no chip), current-week index only.
- [x] **Ledger density toggle** — compact/comfortable, a second small
  toggle beside the theme toggle, persisted in `localStorage` and applied
  pre-paint by the same head script pattern as the theme (`data-density`
  on `<html>`); compact tightens `.entry` padding and the excerpt clamp
  for readers who want the wire-ledger look.
- [x] ~~**Calendar heatmap**~~ — **shipped, then removed 2026-08-10.** Was a
  server-rendered trailing-12-week day-grid (columns = ISO weeks, rows =
  Mon–Sun) at the bottom of the CURRENT-week all-view index, cell intensity
  stepped by that Budapest-local day's summed `item_count`, each cell linking
  into its week's `w/` page. Removed as unnecessary: at a personal digest's
  volume the grid carried no signal the week rail and archive search don't
  already give, and it cost one extra bounded D1 query on every current-week
  page load. The `w/YYYY-Www/` URLs it linked into remain — roadmap 3 owns
  those, and the week rail is the archive navigation.
- [x] **Archive week sparkline** — archive `w/` pages lost the pulse strip
  by design (roadmap 3 gated it to the current week); the week rail's
  center gains seven per-day micro-bars for the rendered week, from rows
  the week query already returns — the pulse visual language, sized for
  the rail. The sparkline was later removed; the week rail remains.
- [x] **D1 FTS5 search** — the deferral finally comes due: the client-side
  filter only sees the rendered week since roadmap 3. A numbered migration
  adds an FTS5 table over `tldr`/`body_md` (+ their `_hu` twins) with sync
  triggers and a one-time rebuild backfill; a `search` route (EN/HU twins,
  same token check/headers/404 philosophy) serves a no-JS `<form
  method=GET>` and server-rendered results (bm25 order, `snippet()`
  excerpts, deep links). Query strings never contain the token beyond the
  path it already lives in; results pages carry the same
  no-store/no-referrer headers as every HTML response. Owner UX pass: the
  index page's own filter box now also live-fetches this route
  (`?fragment=1`, a bare-results partial) and surfaces archive hits in-page
  as you type, deduped against what's already in the rendered ledger; the
  standalone search page above stays the no-JS/deep-link path, unchanged.
- [x] **Ingest v3: story arcs (site side)** — a numbered migration adds a
  nullable `topics` column; `PUT /ingest/:id` accepts an OPTIONAL
  validated `topics` array (slug + label, same shape discipline as
  `source_counts`; absent = old payloads byte-identical). Digest pages
  render an arc line for topics that also appeared in the prior 7 days
  ("×3 this week"), turning isolated briefings into visible threads. Site
  ships first; nothing renders until the app sends data.
- [x] **(digest repo) emit topics** — the app derives per-digest topic
  slugs/labels (prompt contract + deterministic parse), adds them to the
  site ingest payload; ships in the app's own release train (tag →
  homelab bump → deploy), after which arcs light up on new digests.

Steps 1–7 (and the site side of step 8) shipped 2026-08-09: migrations
0005/0006 applied `--remote`, then `wrangler deploy` (version e4511cca);
public-endpoint smoke test passed. The digest-repo step merged as
notification-digest PR #56 and rides that repo's own release train. Still deferred, unchanged:
PWA/offline (the capability-token-in-persistent-storage wrinkle stands).

## Since roadmap 4 (PLAN.md §11)

Roadmaps 1–4 above are a closed historical record. Work after them is tracked in
the digest service's `PLAN.md` (**that lives in the `notification-digest` repo,
not here** — the `PLAN.md §11.x` citations in `schema.sql`, the worker source, and the
`migrations/` headers all point there). What has shipped on the site side:

- **Story arcs** (§11.1) — arc pages at `a/:slug` reconstructed at request time by
  scanning `digests.topics` (JSON1 `json_each`); a `NOW` section on the
  current-week index showing the top active arcs; inline per-section "story so
  far" links from a digest's own headings into the arcs they continue. Briefs stay
  the single source of truth — arcs are a read-time view, never stored.
- **Stable arc identity** — topics gained an optional per-entry `key`. Identity is
  `key` when present, else `slug`, applied everywhere a story is grouped, linked,
  or counted. Rows stored before this keep their slug identity, so old `/a/<slug>`
  URLs resolve forever; this is additive, not a migration.
- **Delta persistence** (§11.3, migration `0007`) — an optional `deltas` array per
  digest, rendering the "What changed" block on digest pages and the
  previously/now line on each arc appearance. Deltas stay keyed on each digest's
  own `slug`, deliberately, because the app matches a delta to a heading *within*
  one digest, never across the arc.
- **Context primers** (§11.6, migration `0008`) — one durable background explainer
  per arc in the `arc_context` table, upserted alongside a normal ingest.
  `context_md` is untrusted model output: this Worker has no markdown renderer and
  renders it as escaped plain-text paragraphs, never HTML.
- **Model provenance** (migration `0010`) — an optional `provenance` object per
  digest (`{summarize: {model, effort, fallback}, translate?: {...}}`),
  rendered in the digest page's colophon directly below the source key, one
  labelled line per leg: "Written by" names the model that summarized the
  brief, "Translated with" the model that translated it (only when this
  digest has a Hungarian version). A leg a fallback model served in place of
  the primary call is marked with `↻` and a muted chip — the same "glyph is the
  marker, not color" posture as the source key's failed-source pills. New
  digests are written by Codex with no fallback provider, so the `↻` marker now
  appears only on older digests. Model ids are shown by short name
  (`claude-opus-5` as "Opus 5", `openai/gpt-5.6-terra` as "GPT-5.6 Terra",
  `gpt-6.2-sol` as "GPT-6.2 Sol" — see
  `modelDisplayName`), with the exact id kept as a hover tooltip; an id the
  map does not recognise renders unchanged. The colophon holds the recorded
  total, source key, and provenance. It is collapsed by default in one native `<details>`
  disclosure, "How this was made" / "Hogyan készült", and print forces it
  open. On screen, spacing separates it from the article. The site's source
  key shows the counts by source and supersedes the article's hidden closing
  coverage line (`p.foot`, "From N items; …" / "Synthesized from …").
- **Catch-up banner and follow list** (§11.2) — client-side, reusing the unread
  fence's `localStorage` stamp.
- **Navigation** — soft navigation swaps internal pages in place when the
  inline `site-css` and `site-client` assets match the fetched page. Missing or
  changed assets trigger a full navigation to load the CSS, client, and markup
  together. A tab opened before this check shipped needs one full reload to
  gain it. Phone switches between All, Daily, and Weekly animate the incoming
  content while the dock stays fixed. Reduced motion uses an instant swap.
  The site also provides a ⌘K command palette, j/k list navigation, and an
  Archive nav link. Digest pages provide All digests links for navigation.
- **Settings and reading** — a settings panel (a popover opened from the bar's
  sliders button; a sidebar card on desktop, a bottom sheet on phones) holding
  language, the three-state theme, text size (XS/S/M/L) and a Cards | Compact
  density setting. The phone dock has a more translucent fill. While Settings
  is open on phones, the page stays in place and you can drag the sheet down
  from its header to dismiss it. The site also has a plain black-on-white print
  stylesheet and an About page for anyone with the capability link. The Sans |
  Serif body-font toggle was retired by the Spatial Glass redesign (below).
- **Spatial Glass redesign** (2026-11) — a ground-up visual pass with the same
  routes and data: a dotted page with a drifting glow, flat translucent cards,
  one floating pill bar (a bottom dock on phones), centred hero headlines, a
  right-hand sidebar from 1040px (Now, Earlier, settings), native `details`
  sections with a pill table of contents, and a timeline for story threads. Sora
  (headings) and Inter (body) are self-hosted from `public/fonts/` (see "Static
  assets"); every colour is a `light-dark()` token. It removed the masthead, the
  floating back button, the sticky headings and the serif/mono type roles.
- **Deployed app version** — the settings panel's About row carries a muted
  `v0.29.21` label at its right edge (About stays at the left). The source is
  `provenance.app_version` (a plain `X.Y.Z` string) on the NEWEST digest that has
  one; the digest app stamps it from the release version baked into its image, so
  the label lags a deploy until the next digest is ingested. No schema or ingest
  change: `provenance` is stored as raw JSON and unknown keys are tolerated, and
  `latestAppVersion` (`src/handlers.js`) reads it with `json_extract`. A value that
  is not strictly `X.Y.Z`, a D1 error, or no digest carrying one all hide the label
  (the row then renders exactly as before) — it can never fail a page.

The execution contract from roadmaps 1–4 still holds, with one clarified term:
a single DEPLOYED script — the source is split across `worker.js` (entry:
routes + dispatch) and `src/` modules (config, auth, http, dates, strings,
hrefs, css, client, chrome, sections, ingest, handlers, render-*), which
wrangler's built-in bundler folds back into one self-contained script at
deploy time, no build configuration involved. Inline CSS, no external
requests, EN/HU parity, both themes, a working no-JS baseline, and the
trust-model headers stay load-bearing exactly as before. The golden tests
under `test/` (npm test) hold every refactor to byte-identical output.

**No longer deferred: PWA + push** (notification-digest `PLAN.md` §11.7,
shipped and deployed 2026-08-27). Roadmaps 1–4 above deferred this four
times over one objection — "the capability token would end up in a
persisted, cached artifact" — and §11.7 splits that objection in two. The
token landing on disk is already true of browser history and any bookmark,
so an installed shortcut is the same exposure class, not a new one. Private
CONTENT landing on disk is the part that stands, and it becomes the
feature's first guardrail: the service worker uses no Cache API at all.
What ships is installable + push-on-arrival, explicitly NOT the offline
reader the old deferral bundled it with — `Cache-Control: private,
no-store` stays honest. The manifest is served token-scoped at
`/t/<token>/manifest.webmanifest`, behind the same gate and the same
indistinguishable 404 as every other route, which answers the companion
"fetched tokenless" objection outright.
