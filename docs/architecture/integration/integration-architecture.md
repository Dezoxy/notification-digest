## Integration Architecture

Every contract in this document is with a system the owner does not control.
Several are explicitly **unofficial** — reverse-engineered or ToS-violating
access the owner has accepted the risk of
([C-03](../requirements/constraints.md)) — and can break without notice. None of
them is documented as an OpenAPI spec; there is no `api/` directory in this
repository. The two ends this system does own — `digest/publish.py` and
`workers/news-site/src/ingest.js` — are the closest thing to a contract this
repository can itself change.

### Collection sources (inbound — this system only ever reads from them)

| Source | Contract | Stability | Authentication | On breakage |
|---|---|---|---|---|
| Telegram (`digest/collectors/telegram.py`) | Official MTProto client protocol (Telethon), reading the owner's own allowlisted chats (`TG_CHAT_ALLOWLIST`) | High as a protocol; the exposure is account-level, not protocol-level ([RISK-002](../risks/architecture-risks.md)) | Long-lived `StringSession` (`TG_SESSION`, `TG_API_ID`/`TG_API_HASH`) — the owner's own personal account, not a bot | `AuthKeyUnregisteredError` on a revoked session is detected explicitly; the collector is flagged failed with a banner, the run continues; recovery is a manual re-login, a runbook step that cannot be unattended |
| X / Twitter (`digest/collectors/x.py`, via `twifork`) | Unofficial reverse-engineered REST transport (`client.v11.notifications_all`), notifications timeline only, no home timeline | Low — upstream `twikit` broke completely once already (March 2026, an X webpack bundle change) | Browser-exported cookie jar (`auth_token` + `ct0`); the rotated jar persists after every clean collect | `InvalidSession` is detected explicitly; collector isolated, banner; recovery is the documented cookie-refresh runbook (README, "Runbook: refreshing the X session cookies") |
| Patreon (`digest/collectors/patreon.py`) | The site's own frontend JSON API (`patreon.com/api/posts`), one paid-tier campaign's posts; used only by the separate `patreon` run mode, structurally excluded from the window sweep | Low — Patreon's terms explicitly prohibit automated access; a dead session degrades to HTTP 200 with every post's body empty rather than an error | `session_id` cookie (`PATREON_SESSION_COOKIE`), the owner's own paid subscription | `current_user_can_view` false on every returned post is the explicit signal the collector keys on, never inferred from status code; recovery is manual cookie refresh — a lost session here risks a paid subscription, not a free account ([RISK-007](../risks/architecture-risks.md)) |
| Polymarket (`digest/collectors/polymarket.py`) | Market-odds data behind the owner's own proxy Worker ([ADR 10](../decisions/0010-route-blocked-collectors-through-egress-proxies.md)); swing-detection over the top-N markets by volume | Medium — a semi-official market data source reached through a proxy this system also depends on | `POLYMARKET_PROXY_KEY` against `POLYMARKET_API_BASE` | Collector isolated, banner; a market that stops reporting simply ages out of `polymarket_probs` after 30 days rather than erroring |
| Hacker News (`digest/collectors/hackernews.py`) | Public Algolia HN Search API (`hn.algolia.com/api/v1/search`, `tags=front_page`) as primary — one request per run, chosen over the official Firebase API to avoid one request per story; when Algolia fails after its retry, falls back to the official Firebase API (`hacker-news.firebaseio.com`, 1 + top_n requests) | High — public API, no auth, no documented rate limit for reasonable personal use | None | Collector isolated, banner; the lowest-risk source in the system by construction |
| RSS/Atom feeds (`digest/collectors/rss.py`) | Standard RSS/Atom via `feedparser`, one feed per `NEWS_FEEDS` entry, no cursor axis (time-window based, not id-based) | Medium — publisher-controlled, and any single feed can disappear or change shape without notice | None | Per-feed fault isolation; one broken feed does not affect any other feed or the run |

Reddit was a collection source until 2026-10-23 and is retired
([ADR 12](../decisions/0012-retire-reddit-collection.md)). Items collected
earlier keep source `reddit` in the state database and on the published site.

### Model providers (outbound — summarization)

| Provider | Contract | Stability | Authentication | On breakage |
|---|---|---|---|---|
| Codex CLI, headless (`codex exec`, `digest/codex_cli.py`) | Subprocess invocation; the only model call, for every lane (window, daily, weekly, patreon, positions, translate, arc-context, verify). Web search is on only in `verify.py` | High under normal operation; the owner's ChatGPT subscription has a usage limit, and the login can expire or be revoked with no automated recovery | The Codex login, restored from the Key Vault secret `digest-codex-auth` for each job that calls the model and stored back when the CLI refreshed it ([ADR 17](../decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md)). No API key and no metered path; the subprocess receives only `PATH`, `HOME` and `CODEX_HOME` | Production has no enabled fallback provider. A failed call (usage limit, timeout, refusal, empty output, expired login) fails that step: the run reports the failure `summarization`, Grafana can evaluate the failure signal and the items wait for the next run. Translation can retry a refusal once if `TRANSLATE_MODEL_FALLBACK` names a distinct model (off by default). Supersedes the fallback chain of [ADR 2](../decisions/0002-summarizer-fallback-chain.md) and [ADR 9](../decisions/0009-fall-back-to-the-claude-api-over-workload-identity-federation.md) ([RISK-005](../risks/architecture-risks.md)) |

### Delivery and publishing contracts (outbound — this system's own two ends)

| Contract | Direction | Stability | Authentication | On breakage |
|---|---|---|---|---|
| Telegram Bot API (`sendMessage`, `digest/publish.py`) — separate from the Telethon collector above | Digest Runner → Telegram | High — official Bot API | `TELEGRAM_NOTIFY_BOT_TOKEN` + `TELEGRAM_NOTIFY_CHAT_ID`, routed to per-kind forum topics via `TELEGRAM_*_THREAD_ID` | Raises on failure; retried on the next run via the digest's own `telegram_sent` pending flag; a per-run 429 breaker exists after the [2026-08-06 Telegram flood incident](../../incidents/2026-08-06-telegram-flood.md) |
| News-site ingest (`PUT /ingest/:id`, `workers/news-site/src/ingest.js`) | Digest Runner → News Site (Cloudflare Worker) | Owner-controlled on both ends — this repository owns the publisher and the Worker, so the contract only breaks on a deliberate mismatch between the two ([ADR 4](../decisions/0004-multi-channel-delivery.md)) | `x-ingest-key` header, compared against `SITE_INGEST_KEY`/`INGEST_KEY`; the Worker fails closed (401) if the secret was never set | Raises on failure in `publish.py`; retried on the next run via the digest's own `site_published` pending flag. The Worker itself rejects an oversized or malformed payload outright (400) rather than partially applying it |
| Connector lane push (`PUT /ingest/lane/<digest_id>`, opt-in) | Digest Runner → News Site | Owner-controlled on both ends. Off unless `CONNECTOR_LANES` names `positions` and/or `patreon`; on for both in production since 2026-12-02 ([ADR 15](../decisions/0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md)) | Same `x-ingest-key` as the ingest above | Idempotent upsert by id into D1 `lane_posts`. A failure leaves `digests.connector_pending` set, makes that lane's run exit non-zero and is retried by the next run of the same lane; Telegram delivery is not blocked. One `positions` post has been observed in `lane_posts` (2026-12-02); no `patreon` post yet |

### Consumers (inbound — a system that reads this system's News Site)

| Consumer | Contract | Stability | Authentication | On breakage |
|---|---|---|---|---|
| ChatGPT (OpenAI), the owner's custom MCP connector | Model Context Protocol over Streamable HTTP, `POST /mcp/<MCP_TOKEN>` on the News Site's workers.dev hostname: stateless JSON-RPC, thirteen read-only tools, `serverInfo` version 0.5.0, in `tools/list` order: `health`, `get_daily_latest`, `get_daily_by_date`, `list_daily_editions`, `get_window_latest`, `list_window_digests`, `get_window_by_id`, `get_weekly_latest`, `list_weekly_digests`, `get_weekly_by_id`, `get_briefing`, `search_digests`, `list_lane_posts`; the first four read the daily editions ([ADR 13](../decisions/0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md)); `list_lane_posts(lane, limit 1..20, default 5)` returns full markdown bodies of the `positions` or `patreon` lane, newest first, from the separate `lane_posts` table ([ADR 15](../decisions/0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md)); the three window tools read the 6-hourly `kind = 'window'` rows already in `digests`: `get_window_latest` and `get_window_by_id(digest_id)` return a full object (`edition_type: "window"`), `list_window_digests(limit 1..12, default 4)` returns summaries without `content` or `sources` ([ADR 16](../decisions/0016-serve-the-window-digests-through-the-mcp-connector.md); deployed 2026-12-04, and ChatGPT has to refresh the connector to see them); [ADR 18](../decisions/0018-extend-the-mcp-connector-and-remove-the-json-api.md) adds, once deployed (decided 2026-12-04, not merged or deployed, no ChatGPT call to the new tools observed): `get_weekly_latest`, `list_weekly_digests(limit 1..12, default 4)` and `get_weekly_by_id(digest_id)` over the `kind = 'weekly'` rows, mirroring the window tools; `get_briefing(since_id?, include_sources?)`, one call for "what is new" (freshness, the newest daily edition, at most four windows since it with a truncation flag, the newest two posts per lane, and `next_since_id` to pass back as `since_id`); `search_digests(query, days 1..365 default 30, kind?, limit 1..10 default 5)`, full-text search over the site's FTS5 index returning summaries with a plain-text snippet; `since_id` (an integer of 0 or more, only rows with a greater id) on the four list tools; `include_sources` (default true) on the six full reads; and freshness keys in `health` | Owner-controlled on the server end; the client end (ChatGPT developer mode) is OpenAI's and can change. Whether a scheduled ChatGPT task can call the connector is unverified | `MCP_TOKEN` in the path, configured as "No authentication"; a wrong token is the uniform 404 for every method | Tool failures are tool errors, not transport errors: `not_published_yet` (today's edition is out about 20:30 Budapest, so a briefing retries later), `not_found`, `invalid_date`, `invalid_limit`, `invalid_id`, and, with ADR 18, `invalid_since_id`, `invalid_argument`, `invalid_query`, `invalid_days`, `invalid_kind`; `list_lane_posts` returns an empty list for a lane with no posts yet (no `patreon` post has been published since 2026-12-02). Nothing in the runner depends on it, so a broken connector affects only the owner's briefing. Detail: `workers/news-site/README.md`, "MCP endpoint" |

The News Site's read-only JSON API (`/api/v1/<API_TOKEN>/…`) is removed by
[ADR 18](../decisions/0018-extend-the-mcp-connector-and-remove-the-json-api.md) (decided 2026-12-04, not yet deployed). It never had a
consumer, because ChatGPT's browsing tool refuses the site's hostnames. After
the deploy every `/api/v1/…` path is the uniform 404, and the leftover secret
`API_TOKEN` is deleted by hand (not done yet).

### What is deliberately not here

API contracts this repository does not own are not restated as OpenAPI or an
equivalent spec — there is no `api/` directory in this repository, and a
previous version of this document's link to one did not correspond to anything
on disk. The exact request/response shapes summarized above live in the source
modules cited in each row (`digest/collectors/*.py`, `digest/publish.py`,
`workers/news-site/src/ingest.js`), not here.
