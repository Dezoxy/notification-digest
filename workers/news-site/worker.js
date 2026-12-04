/**
 * news-site: the private digest archive for the notification-digest service
 * (github.com/Dezoxy/notification-digest).
 *
 * ACCESS MODEL — capability links, not login:
 *   The whole site lives under an unguessable token path (`/t/<SITE_TOKEN>/`)
 *   shared once in a private Telegram group. There is deliberately no login
 *   form and no Cloudflare Access on this hostname (see
 *   cloudflare-terraform's news_site.tf and modules/access's
 *   local.public_bypass_apps carve-out) — the token in the URL IS the auth.
 *   Anyone who has the URL can read; anyone who doesn't gets an
 *   indistinguishable 404, same as any other wrong path.
 *
 * Four separate secrets, four separate audiences:
 *   - SITE_TOKEN — the reader-facing capability token, part of the URL path.
 *   - INGEST_KEY — a machine credential the digest VM sends as `x-ingest-key`
 *     to push new digests. Never exposed to readers.
 *   - API_TOKEN — a read-only machine credential in the path of /api/v1/...,
 *     scoped to the daily-edition JSON. Optional: the API is off when unset.
 *   - MCP_TOKEN — a read-only credential in the path of /mcp/<MCP_TOKEN>, the
 *     MCP (Model Context Protocol) endpoint for chat clients such as ChatGPT.
 *     Optional: the endpoint is off when unset.
 *   All are compared timing-safely (hash-then-timingSafeEqual — see
 *   keyMatches in src/auth.js), the same pattern as the sibling polymarket-proxy
 *   Worker. No secret lives in source or wrangler.jsonc; all are set
 *   with `wrangler secret put`.
 *
 * Routes: URL grammar is /t/:token/(hu/)?(daily/|weekly/)?( | d/:id) plus
 * the standalone /t/:token/(hu/)?search, /t/:token/(hu/)?a/:slug, and
 * /t/:token/(hu/)?about endpoints — the language segment always comes
 * first, then either an optional literal "daily/" or "weekly/" view
 * segment, the literal "search" endpoint, the literal "a/:slug" arc-page
 * endpoint, or the literal "about" endpoint (search, arc, and about pages
 * have no daily/weekly/week variant of their own — each spans, or stands
 * outside, the whole archive rather than belonging to one view). No view
 * segment is the ALL view (every digest, mixed).
 *   GET  /robots.txt              -> disallow all except ChatGPT-User on /api/v1/, no token
 *   GET  /favicon.svg             -> tab icon, no token needed (legacy path, 1 day)
 *   GET  /favicon.v2.svg          -> same bytes, versioned + immutable (ICON_VERSION)
 *   GET  /fonts/*                 -> NOT this Worker: Workers Static Assets serves
 *                                    public/fonts before the Worker runs (tokenless,
 *                                    immutable); unknown paths still reach the 404 below
 *   GET  /icon-512.png            -> PWA icon (purpose "any"), no token needed
 *                                    (each icon below also at /NAME.v2.png: versioned,
 *                                    immutable; pages reference only those)
 *   GET  /icon-maskable-512.png   -> PWA icon (purpose "maskable"), no token needed
 *   GET  /apple-touch-icon.png    -> iOS Home Screen icon, no token needed
 *   PUT  /ingest/:id              -> upsert a digest (x-ingest-key required)
 *   PUT  /ingest/lane/:id         -> upsert a lane post (positions/patreon) into lane_posts
 *                                    (x-ingest-key required); readable only via MCP, never the site
 *   GET  /t/:token/               -> index (EN, all view), newest-first, grouped by day
 *   GET  /t/:token/d/:id          -> single digest (EN, all view), with prev/next nav
 *   GET  /t/:token/daily/         -> same index, EN, filtered to kind='daily' only
 *   GET  /t/:token/daily/d/:id    -> same digest page, EN, prev/next stays within kind='daily'
 *   GET  /t/:token/weekly/        -> same index, EN, filtered to kind='weekly' only
 *   GET  /t/:token/weekly/d/:id   -> same digest page, EN, prev/next stays within kind='weekly'
 *   GET  /t/:token/hu/            -> same index, Hungarian chrome + translations, all view
 *   GET  /t/:token/hu/d/:id       -> same digest page, Hungarian chrome + translations, all view
 *   GET  /t/:token/hu/daily/      -> same index, Hungarian chrome, daily view
 *   GET  /t/:token/hu/daily/d/:id -> same digest page, Hungarian chrome, daily view
 *   GET  /t/:token/hu/weekly/     -> same index, Hungarian chrome, weekly view
 *   GET  /t/:token/hu/weekly/d/:id -> same digest page, Hungarian chrome, weekly view
 *   GET  /t/:token/search         -> full-text search (EN), query text in ?q=, whole archive
 *   GET  /t/:token/hu/search      -> same search, Hungarian chrome
 *   GET  /t/:token/a/:slug        -> arc page (EN): every digest carrying that topic slug
 *   GET  /t/:token/hu/a/:slug     -> same arc page, Hungarian chrome
 *   GET  /t/:token/about          -> about page (EN): static, no D1 query beyond the token check
 *                                    and the settings panel's version lookup
 *   GET  /t/:token/hu/about       -> same about page, Hungarian chrome
 *   GET  /t/:token/manifest.webmanifest    -> web app manifest, start_url = the EN token root
 *   GET  /t/:token/hu/manifest.webmanifest -> same manifest, start_url = the HU token root
 *   GET  /t/:token/sw.js          -> service worker; its URL IS its scope
 *   GET  /t/:token/push/key       -> the VAPID public key (token-gated, but public by design)
 *   POST /t/:token/push/subscribe -> store/refresh one device's push subscription
 *   POST /t/:token/push/unsubscribe -> forget one device
 *   POST /t/:token/push/latest    -> what the service worker should show, localized (the token root)
 *   GET  /api/v1/:token/digests/daily/latest      -> JSON API (API_TOKEN, not SITE_TOKEN): newest daily
 *   GET  /api/v1/:token/digests/daily/YYYY-MM-DD  -> JSON API: daily edition for that Budapest date
 *   GET  /api/v1/:token/digests/daily?limit=N     -> JSON API: newest N daily editions (1-14, default 7)
 *   GET  /api/v1/:token/health                    -> JSON API: status + latest daily edition
 *   POST /mcp/:token              -> MCP server (MCP_TOKEN, Streamable HTTP, stateless): eight read-only tools
 *   other methods on /mcp/:token  -> 405 (allow: POST), only with a valid token
 *   anything else                 -> plain 404, wrong token included
 *
 * Story-arc pages (PLAN.md §11.1 PR A, this feature): a slug is the digest
 * app's own `derive_topics` fold of a section heading (notification-digest
 * repo, digest/publish.py) — the SAME slug already used for the "×N this
 * week" arc line on digest pages (ingest v3, roadmap 4 step 8). An arc page
 * is DERIVED, never stored: handleArcPage scans `digests.topics` (SQLite
 * JSON1 via json_each) for every digest carrying the slug and reconstructs
 * the chain at request time — briefs stay the single source of truth, arcs
 * are just a read-time view over them (§11.1 guardrail: no storyline-first
 * storage inversion). The slug-stability contract this depends on
 * (`_slugify`, notification-digest repo) and the digest-HTML-to-#sN-anchor
 * coupling (buildSectionToc in src/sections.js) are now PUBLIC URL/link contracts, not
 * just internal join keys — see findArcSectionAnchor's comment for how a
 * deep link degrades safely (never wrongly) when that coupling can't be
 * resolved unambiguously.
 *
 * Stable arc keys (PLAN.md §11.1 site half, this feature's second cut): a
 * heading gets reworded run to run, so plain slug identity fragments one
 * continuing story into many never-recurring slugs. Topics gained an
 * OPTIONAL per-entry `key` for this reason — a short, stable identifier the
 * digest app derives once and carries across runs. "Arc identity" is now
 * `key` when present, else `slug` (see arcIdentity/ARC_IDENTITY_SQL), applied
 * everywhere a story is grouped, linked, or counted: handleArcPage's chain
 * query, computeNowArcs' grouping, every arcHref call site, and
 * handleDigestPage's topicArcs recurrence count. Every row stored before
 * this change has topics WITHOUT `key`, so its identity is unchanged (its
 * own slug) and `/a/<that-slug>` keeps resolving forever — this is additive
 * identity plumbing, not a slug migration. Deltas are the deliberate
 * exception: they stay keyed on each digest's own `slug` (see renderDeltas
 * and the per-appearance delta match in handleArcPage), because
 * map_deltas_to_slugs matches a delta to a heading WITHIN one digest, never
 * across the arc.
 *
 * Hungarian support (EN | HU switcher in the settings panel): this Worker only
 * STORES and SERVES translations — it never translates anything itself.
 * The digest app optionally sends tldr_hu/body_html_hu/body_md_hu alongside
 * the English fields on PUT /ingest/:id; all three are NULL together when
 * the app didn't produce a translation for that digest, and the /hu/ pages
 * fall back to the English tldr/body_html with a small in-page note when
 * that happens. The /hu/ routes are parameterized variants of the same
 * handlers, same token check, same headers, same 404 philosophy — a wrong
 * token on a /hu/ path 404s byte-identically to a wrong token anywhere else.
 *
 * Daily-brief view (All | Daily | Weekly tabs in the top bar, next to
 * EN | HU): every digest carries a `kind` column, 'window' (the regular
 * 3-hourly digest, the default), 'daily' (the once-daily 20:00 synthesis),
 * or 'weekly' (the once-a-week Sunday-evening synthesis of the week's daily
 * briefs). The "daily/" URL segment filters the index to kind='daily' ONLY,
 * and "weekly/" filters it to kind='weekly' ONLY — each kind is never in
 * the OTHER kind's view, only in the All view alongside every other kind,
 * badged the same way — and constrains a digest page's prev/next to that
 * same kind too, so a reader in one of those views hops brief-to-brief
 * instead of through every window digest (or the other brief kind) in
 * between. Since a digest of a different kind has no home in the daily or
 * weekly view, the view switcher's "other view" link ALWAYS points at that
 * view's index, never at a digest page — true on the index itself
 * (index -> index, the obvious case) and also when switching view away from
 * a digest page (digest -> that view's index, because the current digest
 * may not exist in the target view).
 *
 * Installable shell (PLAN.md §11.7): the site ships a token-scoped web app
 * manifest and a service worker, so it can be added to a Home Screen — which
 * on iOS is the ONLY context Web Push is delivered in, and is therefore the
 * prerequisite this exists to satisfy rather than packaging for its own sake.
 * The manifest sits behind the same token gate as every page (that is the
 * answer to the "fetched tokenless" objection that deferred PWA across four
 * roadmaps); the icons deliberately do not, on the same reasoning that keeps
 * /favicon.svg tokenless. The service worker's script URL is its scope, so it
 * addresses the site through self.registration.scope and never has to store
 * the capability token. It uses NO Cache API, anywhere, by design: the token
 * reaching disk is an exposure class bookmarks already carry, but private
 * digest CONTENT reaching disk is not, and Cache-Control: private, no-store
 * has to stay honest. What ships is installable + push, explicitly NOT an
 * offline reader — see src/pwa.js's file header before adding a cache there.
 *
 * body_html and body_html_hu both arrive PRE-SANITIZED by the app (nh3) and
 * are stored/served verbatim — they are the only fields ever inserted into
 * a response without HTML-escaping, and only ever into the <article> slot.
 * Every other D1-sourced value goes through esc().
 *
 * Source layout: THIS file is the entry — the header you are reading, the
 * route patterns, and the dispatch. Everything else lives in src/, which
 * wrangler's bundler folds back into one deployed script (no build config):
 *
 *   config.js     tunable caps, shape regexes, the arc-identity fold
 *   auth.js       keyMatches/tokenMatches/apiTokenMatches/mcpTokenMatches (timing-safe secret compare)
 *   http.js       response constructors + esc()
 *   dates.js      Europe/Budapest formatting, ISO-week arithmetic
 *   strings.js    the EN/HU chrome vocabulary
 *   hrefs.js      URL-grammar builders + the language/view switchers
 *   sections.js   the #sN anchor contract (buildSectionToc et al)
 *   css.js        the stylesheet, one static string
 *   client.js     the client-side script, one static string
 *   chrome.js     pageChrome — the shell every page renders into
 *   icons.js      the three base64 PWA PNGs (same mark as FAVICON_SVG)
 *   pwa.js        buildManifest + buildServiceWorker (PLAN.md §11.7)
 *   push.js       the push/* endpoints and their validators
 *   vapid.js      ES256 JWT signing for the push services (RFC 8292)
 *   notify.js     the fan-out: claim-once, newest-only, prune
 *   ingest.js     PUT /ingest: handler + every validator
 *   lanes.js      PUT /ingest/lane + the MCP read of lane_posts (the only module that touches it)
 *   api.js        read-only JSON API (/api/v1, API_TOKEN)
 *   mcp.js        MCP server (/mcp, MCP_TOKEN): JSON-RPC, eight read-only tools
 *   handlers.js   the GET page handlers
 *   render-*.js   per-page renderers (shared helpers in render-shared.js)
 *
 * `npm test` (node --test, no dependencies) holds all of it to byte-identical
 * output against committed golden pages — see test/README.md.
 */

import { notFound } from "./src/http.js";
import { isoWeeksInYear } from "./src/dates.js";
import { viewSeg } from "./src/hrefs.js";
import { FAVICON_SVG } from "./src/chrome.js";
import { APPLE_TOUCH_ICON, ICON_512, ICON_MASKABLE_512, versionedIconPath } from "./src/icons.js";
import { buildManifest, buildServiceWorker } from "./src/pwa.js";
import {
  handlePushKey,
  handlePushLatest,
  handlePushSubscribe,
  handlePushUnsubscribe,
} from "./src/push.js";
import { mcpTokenMatches, tokenMatches } from "./src/auth.js";
import { handleApiHealth, handleDailyApi } from "./src/api.js";
import { handleMcp } from "./src/mcp.js";
import { handleIngest } from "./src/ingest.js";
import { handleLaneIngest } from "./src/lanes.js";
import {
  handleAboutPage,
  handleArcPage,
  handleDigestPage,
  handleIndexPage,
  handleSearchPage,
} from "./src/handlers.js";

// ── entry point ─────────────────────────────────────────────────────────

// Route patterns, hoisted: a regex literal inside fetch() is re-created on
// every request. The URL grammar itself is documented in the file header —
// these are that table, in the dispatch order below.
// The URL grammar's daily/weekly segment folded to a view name — the same
// fold both index and digest dispatch need, and the exact inverse of
// viewSeg() over in the href builders.
function viewFromSeg(seg) {
  return seg === "daily/" ? "daily" : seg === "weekly/" ? "weekly" : "all";
}

// Each icon is served at its legacy unversioned path (installed apps and old
// manifests still request it; 86400s) AND at the versioned path the pages
// reference (immutable: the URL changes whenever the bytes do, see
// ICON_VERSION in src/icons.js).
const CACHE_LEGACY = "public, max-age=86400";
const CACHE_VERSIONED = "public, max-age=31536000, immutable";

const PNG_ASSETS = {};
const ICON_BASES = {
  "/icon-512.png": ICON_512,
  "/icon-maskable-512.png": ICON_MASKABLE_512,
  "/apple-touch-icon.png": APPLE_TOUCH_ICON,
};
for (const [base, bytes] of Object.entries(ICON_BASES)) {
  PNG_ASSETS[base] = { bytes, cache: CACHE_LEGACY };
  PNG_ASSETS[versionedIconPath(base)] = { bytes, cache: CACHE_VERSIONED };
}
const FAVICON_ROUTES = {
  "/favicon.svg": CACHE_LEGACY,
  [versionedIconPath("/favicon.svg")]: CACHE_VERSIONED,
};

const ROUTE_INGEST = /^\/ingest\/(\d+)$/;
// Lane posts (positions/patreon): their own path, so neither ingest regex can
// shadow the other, and their own table, which no site query reads.
const ROUTE_INGEST_LANE = /^\/ingest\/lane\/(\d+)$/;

const ROUTE_DIGEST = /^\/t\/([^/]+)\/(hu\/)?(daily\/|weekly\/)?d\/(\d+)$/;

const ROUTE_SEARCH = /^\/t\/([^/]+)\/(hu\/)?search$/;

const ROUTE_ARC = /^\/t\/([^/]+)\/(hu\/)?a\/([a-z0-9-]{1,64})$/;

const ROUTE_ABOUT = /^\/t\/([^/]+)\/(hu\/)?about$/;

const ROUTE_MANIFEST = /^\/t\/([^/]+)\/(hu\/)?manifest\.webmanifest$/;

const ROUTE_SW = /^\/t\/([^/]+)\/sw\.js$/;

// No "hu/" variant, deliberately: these four are machine endpoints, not
// pages. The service worker only ever knows the EN scope (its own script
// URL), and a subscription's language is a stored FIELD rather than a URL
// segment — a /hu/ page subscribes through this same path and says
// {"lang":"hu"} in the body. See src/push.js.
const ROUTE_PUSH = /^\/t\/([^/]+)\/push\/(key|subscribe|unsubscribe|latest)$/;

// Read-only JSON API, authenticated by API_TOKEN (not SITE_TOKEN). See src/api.js.
const ROUTE_API_DAILY = /^\/api\/v1\/([^/]+)\/digests\/daily(?:\/(latest|\d{4}-\d{2}-\d{2}))?$/;

const ROUTE_API_HEALTH = /^\/api\/v1\/([^/]+)\/health$/;

// MCP endpoint, authenticated by MCP_TOKEN (not API_TOKEN). See src/mcp.js.
const ROUTE_MCP = /^\/mcp\/([^/]+)$/;

const ROUTE_INDEX = /^\/t\/([^/]+)\/(hu\/)?(daily\/|weekly\/)?(?:w\/(\d{4})-W(\d{2})\/)?$/;

// Named groups override every `*` group (RFC 9309), including the managed
// `User-agent: * / Allow: /` block Cloudflare prepends. ChatGPT-User
// (user-initiated fetches) may read only the token-gated /api/v1/ prefix,
// which reveals no token; OAI-SearchBot and everyone else stay disallowed.
export const ROBOTS_TXT =
  [
    "User-agent: ChatGPT-User",
    "Allow: /api/v1/",
    "Disallow: /",
    "",
    "User-agent: OAI-SearchBot",
    "Disallow: /",
    "",
    "User-agent: *",
    "Disallow: /",
  ].join("\n") + "\n";

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname;

    if (request.method === "GET" && path === "/robots.txt") {
      return new Response(ROBOTS_TXT, {
        headers: { "content-type": "text/plain; charset=utf-8" },
      });
    }

    // Tokenless like robots.txt: an icon reveals nothing about the site's
    // content (robots.txt already concedes "something is served here"), and
    // browsers fetch favicons before any page-level auth context exists.
    if (request.method === "GET" && Object.hasOwn(FAVICON_ROUTES, path)) {
      return new Response(FAVICON_SVG, {
        headers: {
          "content-type": "image/svg+xml",
          // Icons are requested constantly — long cache, unlike the
          // no-store pages (the icon carries no private data). The
          // versioned path is immutable, the legacy one revalidates daily.
          "cache-control": FAVICON_ROUTES[path],
        },
      });
    }

    // The PWA icons (PLAN.md §11.7), tokenless for exactly the reason the
    // favicon above is: an icon carries no private data, and a manifest's
    // icon URLs get persisted into the installed app record — keeping them
    // off the token path means that record embeds the capability token
    // once (in start_url/scope/id) instead of three times more beside it.
    const icon = Object.hasOwn(PNG_ASSETS, path) ? PNG_ASSETS[path] : null;
    if (icon && request.method === "GET") {
      return new Response(icon.bytes, {
        headers: {
          "content-type": "image/png",
          "cache-control": icon.cache,
        },
      });
    }

    const ingestMatch = path.match(ROUTE_INGEST);
    if (ingestMatch) {
      if (request.method !== "PUT") return notFound();
      return handleIngest(request, env, ingestMatch[1], ctx);
    }

    const laneIngestMatch = path.match(ROUTE_INGEST_LANE);
    if (laneIngestMatch) {
      if (request.method !== "PUT") return notFound();
      return handleLaneIngest(request, env, laneIngestMatch[1]);
    }

    // The optional "hu/" segment selects the Hungarian chrome/translations,
    // and the optional "daily/" or "weekly/" segment (only ever AFTER "hu/",
    // never before) selects that brief-only view; everything else about the
    // route (token check, id shape, 404s) is identical across every
    // language×view combination — see handleIndexPage/handleDigestPage,
    // which take `lang` and `view` as plain parameters rather than being
    // duplicated per combination.
    const digestMatch = path.match(ROUTE_DIGEST);
    if (digestMatch && request.method === "GET") {
      const lang = digestMatch[2] ? "hu" : "en";
      const view = viewFromSeg(digestMatch[3]);
      return handleDigestPage(env, digestMatch[1], digestMatch[4], url, lang, view);
    }

    // Search (roadmap 4 step 7): a standalone endpoint, not part of the
    // index/digest grammar below — no "daily/"/"weekly/" or "w/" variant
    // (search spans the whole archive, see the file-header comment). Query
    // text comes from url.searchParams, never the path.
    const searchMatch = path.match(ROUTE_SEARCH);
    if (searchMatch && request.method === "GET") {
      const lang = searchMatch[2] ? "hu" : "en";
      return handleSearchPage(env, searchMatch[1], url, lang);
    }

    // Arc page (§11.1 PR A): also standalone, no daily/weekly/w/ variant,
    // same reasoning as search — a story arc spans the whole archive, not
    // one view. The slug shape (`[a-z0-9-]{1,64}`) is enforced RIGHT HERE,
    // in the route regex, the same way the digest-id route above enforces
    // `\d+` — anything a shorter/looser check would catch never even
    // reaches handleArcPage, so a malformed slug 404s before touching the
    // DB by construction, not by a separate guard the handler has to
    // remember to run first.
    const arcMatch = path.match(ROUTE_ARC);
    if (arcMatch && request.method === "GET") {
      const lang = arcMatch[2] ? "hu" : "en";
      return handleArcPage(env, arcMatch[1], arcMatch[3], url, lang);
    }

    // About page (static, no-JS, no D1 query beyond the token check and the
    // settings panel's version lookup): also
    // standalone, same shape as search/arc just above — no daily/weekly/w/
    // variant, since the about text doesn't depend on which view a reader
    // came from. Reuses the exact same token-gate/404 contract as every
    // other route here (see handleAboutPage) — a wrong token 404s
    // byte-identically to a wrong token anywhere else.
    const aboutMatch = path.match(ROUTE_ABOUT);
    if (aboutMatch && request.method === "GET") {
      const lang = aboutMatch[2] ? "hu" : "en";
      return handleAboutPage(env, aboutMatch[1], url, lang);
    }

    // The PWA shell (PLAN.md §11.7). Both are token-gated exactly like a
    // page — a wrong token 404s byte-identically — which is the whole
    // answer to the "the manifest would be fetched tokenless" objection
    // that deferred this feature across four roadmaps. Neither is HTML, so
    // neither goes through pageChrome or the golden renderer; both are
    // built in src/pwa.js.
    const manifestMatch = path.match(ROUTE_MANIFEST);
    if (manifestMatch && request.method === "GET") {
      if (!(await tokenMatches(env, manifestMatch[1]))) return notFound();
      const lang = manifestMatch[2] ? "hu" : "en";
      return new Response(buildManifest(url.hostname, manifestMatch[1], lang), {
        headers: {
          "content-type": "application/manifest+json; charset=utf-8",
          // Same posture as every token-bearing response here: this one
          // embeds start_url, so it is as private as the URL itself.
          "referrer-policy": "no-referrer",
          "x-robots-tag": "noindex, nofollow",
          "cache-control": "private, no-store",
        },
      });
    }

    const swMatch = path.match(ROUTE_SW);
    if (swMatch && request.method === "GET") {
      if (!(await tokenMatches(env, swMatch[1]))) return notFound();
      return new Response(buildServiceWorker(swMatch[1]), {
        headers: {
          "content-type": "text/javascript; charset=utf-8",
          "referrer-policy": "no-referrer",
          "x-robots-tag": "noindex, nofollow",
          // no-store, not the 24h a script would normally earn: the update
          // check for a service worker is a byte-comparison of THIS
          // response, so a cached copy is how a worker gets stuck on an old
          // version. Browsers already bypass HTTP cache for the worker
          // script itself; this makes that explicit rather than relying on
          // it, and matches the private posture of the token path anyway.
          "cache-control": "private, no-store",
        },
      });
    }

    // Web Push subscription endpoints (PLAN.md §11.7, PR B). Token-gated
    // inside each handler, same notFound() contract as everywhere else.
    // Nothing here SENDS a push — that is PR C.
    const pushMatch = path.match(ROUTE_PUSH);
    if (pushMatch) {
      const [, pushToken, action] = pushMatch;
      // GET for the key (it is a read of a constant), POST for the other
      // three (two of them write, and the third carries a capability in its
      // body that has no business in a URL — see src/push.js's header).
      const wantMethod = action === "key" ? "GET" : "POST";
      if (request.method !== wantMethod) return notFound();
      if (action === "key") return handlePushKey(env, pushToken);
      if (action === "subscribe") return handlePushSubscribe(request, env, pushToken);
      if (action === "unsubscribe") return handlePushUnsubscribe(request, env, pushToken);
      return handlePushLatest(request, env, pushToken);
    }

    // Roadmap 3 (weekly pagination): one optional, always-LAST segment,
    // `w/YYYY-Www/` — the digest-page regex above stays untouched, digest
    // pages have no week address (prev/next crosses week boundaries
    // invisibly, unchanged). Root index (no w/ segment) = the current week.
    const indexMatch = path.match(ROUTE_INDEX);
    if (indexMatch && request.method === "GET") {
      const lang = indexMatch[2] ? "hu" : "en";
      const view = viewFromSeg(indexMatch[3]);
      let weekParam = null;
      if (indexMatch[4] !== undefined) {
        const year = Number(indexMatch[4]);
        const week = Number(indexMatch[5]);
        // Strict shape/value validation: week 1-53, and 53 only for ISO
        // years that actually have a 53rd week. Anything else 404s
        // indistinguishably from an unknown path (same trust model as
        // every other route here — no hint that the shape was "close").
        // Valid-shaped FUTURE weeks are deliberately allowed through (they
        // just render empty) — see handleIndexPage.
        if (week < 1 || week > 53 || (week === 53 && isoWeeksInYear(year) !== 53)) {
          return notFound();
        }
        weekParam = { year, week };
      }
      return handleIndexPage(env, indexMatch[1], url, lang, view, weekParam);
    }

    const apiDailyMatch = path.match(ROUTE_API_DAILY);
    if (apiDailyMatch && request.method === "GET") {
      return handleDailyApi(env, apiDailyMatch[1], apiDailyMatch[2], url);
    }

    const apiHealthMatch = path.match(ROUTE_API_HEALTH);
    if (apiHealthMatch && request.method === "GET") {
      return handleApiHealth(env, apiHealthMatch[1]);
    }

    // Token first, for every method: a wrong token (or no MCP_TOKEN) is the
    // uniform 404, so only a valid-token caller ever sees the 405.
    const mcpMatch = path.match(ROUTE_MCP);
    if (mcpMatch) {
      if (!(await mcpTokenMatches(env, mcpMatch[1]))) return notFound();
      if (request.method !== "POST") {
        return new Response("Method Not Allowed", {
          status: 405,
          headers: {
            allow: "POST",
            "content-type": "text/plain; charset=utf-8",
            "cache-control": "private, no-store",
            "referrer-policy": "no-referrer",
            "x-content-type-options": "nosniff",
            "x-robots-tag": "noindex, nofollow",
          },
        });
      }
      return handleMcp(request, env);
    }

    // Unknown path, or a token-gated route hit with the wrong method — same
    // response either way, so route shape never leaks anything either.
    return notFound();
  },
};
