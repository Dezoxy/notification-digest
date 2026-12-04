## Data Ownership

One owner, one operator, one reader ([C-01](../requirements/constraints.md)):
there is no cross-team ownership question here in the usual sense. What this
document tracks instead is which store is authoritative for which dataset,
who can read it, whether the content is the owner's own or written by a
third party, and — the sharper question for a single-owner service — what
the owner can and cannot actually delete once it exists.

| Dataset | System of record | Who can read it | Third-party authored? | Can the owner delete it? |
|---|---|---|---|---|
| Collected items (Telegram/X/Patreon/Polymarket/Hacker News/RSS content, plus historical Reddit items) | `state.db` on the VM | The owner, via direct VM/database access. Never exposed as raw items to any reader | Yes for Telegram/X/Patreon and the historical Reddit items (other people's messages and posts); no for Polymarket/Hacker News/RSS (already-public market data and articles) | Yes, by editing `state.db` directly — but the source content still exists at Telegram/X/Reddit/Patreon regardless, and a summary derived from it may already be published (see below) |
| Digest bodies (`body_md`/`body_html`, summaries and deep links) | `state.db` (authoritative); Cloudflare D1 (disposable copy) | Anyone holding the current `SITE_TOKEN` capability link, plus the owner via Telegram/e-mail, and ChatGPT (OpenAI) on request through the MCP connector holding `MCP_TOKEN` ([ADR 13](../decisions/0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md)), including the 6-hour window digests ([ADR 16](../decisions/0016-serve-the-window-digests-through-the-mcp-connector.md)), and, once [ADR 18](../decisions/0018-extend-the-mcp-connector-and-remove-the-json-api.md) is deployed, the weekly briefs and a full-text search over all of them | Derived — an LLM synthesis of third-party content, not a copy of it | Partially. The owner can edit or delete a `state.db` row and re-publish to overwrite D1's copy of it, and can rotate `SITE_TOKEN` to cut off every existing reader link at once (`MCP_TOKEN` likewise for ChatGPT). There is no way to un-publish a digest a reader has already fetched, cached, or forwarded, nor to recall what OpenAI received |
| Lane posts (`positions` and `patreon` digests, opt-in through `CONNECTOR_LANES`) | `state.db` (authoritative, `digests` rows with `connector_pending` while a push is outstanding); Cloudflare D1 `lane_posts` (disposable copy, never pruned, not backed up separately) | The owner via Telegram, and ChatGPT (OpenAI) on request through the `list_lane_posts` MCP tool holding `MCP_TOKEN` ([ADR 15](../decisions/0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md)). No HTML route, search, arc page, push or JSON API reads the table | Derived — an LLM summary of third-party content (Patreon posts are paywalled content the owner subscribes to) | Partially. The owner can delete a `state.db` row or a `lane_posts` row, and rotate `MCP_TOKEN` to cut ChatGPT off. There is no way to recall what OpenAI received. Enabled in production since 2026-12-02 |
| Relay-forwarded posts (`relay` mode) | Not stored as application data at all — only a per-channel cursor | Members of the destination Telegram topic | Yes — forwarded verbatim, by the owner's own explicit configuration ([C-04](../requirements/constraints.md)) | The owner can delete the forwarded Telegram message itself (an ordinary Telegram action); there is no separate application record to delete, because none exists |
| Push subscription records | Cloudflare D1 only (`push_subscriptions`, `push_sent`) | The News Site's own push sender; not exposed to a reader | No — the owner's own device/browser metadata | Yes — a device can unsubscribe itself, or a subscription is dropped automatically after `MAX_PUSH_FAILURES` consecutive failures or a 404/410 from the push service |
| Personal account credentials (`TG_SESSION`, X/Patreon session cookies) | Azure Key Vault | The owner only | No — these are the owner's own accounts | Yes — rotated or revoked by the owner at any time; revocation also breaks collection from that source until re-authenticated. Reddit was retired ([ADR 12](../decisions/0012-retire-reddit-collection.md)), so no Reddit credential remains; its secrets are deleted from the vault at teardown |
| News Site secrets (`SITE_TOKEN`, `INGEST_KEY`, `MCP_TOKEN`; `API_TOKEN` is removed with the JSON API, [ADR 18](../decisions/0018-extend-the-mcp-connector-and-remove-the-json-api.md)) | Azure Key Vault (source of truth for deploy) and Cloudflare's own secret store (live copy) | The owner only; `MCP_TOKEN` is also stored by OpenAI in the connector URL | No | Yes — rotated independently of each other; see `workers/news-site/README.md`, "Key rotation" |

### Rules

- **`state.db` is the only writable system of record.** Cloudflare D1 has no
  write path back into `state.db`; it receives whole-row upserts from the
  Digest Runner and nothing else. A change made directly in D1 (a manual
  `wrangler d1 execute`, for instance) is invisible to `state.db` and will be
  silently overwritten by the next ordinary ingest of that digest id.
- **The News Site never reads `state.db` directly**, and no credential it
  holds would let it. Every piece of content it serves arrived through one
  `PUT /ingest/:id` call.
- **This system does not claim ownership of third-party content.** Item text
  collected from Telegram, X, Reddit, and Patreon remains the property (and,
  where applicable, the personal data) of whoever wrote it. This system
  holds a copy for the sole purpose of summarizing it for the owner, ages
  that copy out ([../security/data-classification.md](../security/data-classification.md)),
  and — outside the `relay` lane — never republishes it verbatim.
- **Deletion here is real but not global.** Removing a row from `state.db`,
  rotating `SITE_TOKEN`, or deleting a forwarded Telegram message all take
  effect immediately within this system's own stores, but none of them can
  reach content a reader has already saved, a search engine has indexed (the
  News Site sends `X-Robots-Tag: noindex, nofollow` specifically to
  discourage this, but cannot guarantee it), or that still exists unchanged
  at the original third-party source. There is no mechanism in this system
  for propagating a deletion request back to Telegram, X, Reddit, or
  Patreon — nor could there be, since this system is a reader of those
  platforms, not their operator.
- **A new consumer of digest data is added to the News Site's ingest payload
  or a new Telegram message, never given direct database access** — the
  same "add to the interface, don't read the store" discipline the
  state.db/D1 split already enforces structurally.
