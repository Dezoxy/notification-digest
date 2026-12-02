# 15. Serve the positions and patreon lanes through the MCP connector

Date: 2026-12-02

## Status

Accepted

Amends [13. Serve the digest to ChatGPT through an MCP connector](0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md):
the connector, its token and its read-only shape are unchanged, but it now also
serves two lanes ADR 13 left out, through a fifth tool.

Decided on 2026-12-02 and live the same day. On 2026-12-02 the owner applied
the D1 migration (`workers/news-site/migrations/0011-lane-posts.sql`) to the
production database and deployed the Worker.
[PR #345](https://github.com/Dezoxy/notification-digest/pull/345) merged and
shipped in release `v2026.12.5`. `CONNECTOR_LANES=positions,patreon`
was set in the Azure job settings and applied together with the image
`2026.12.5` through the manual plan/apply (0 added, 9 changed, 0 destroyed); a
plan run afterwards reported no changes.

Observed: at 21:25 UTC one `positions` post (a 17-item update) reached the
Worker's `lane_posts` table, which also shows that the runner's state database
had migrated to schema version 9. Not yet observed: a `patreon` post in
`lane_posts` (none had been published since the lanes were enabled) and any
`list_lane_posts` call from ChatGPT.

## Context

[ADR 13](0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md) lets the
owner's ChatGPT read the daily edition through the News Site Worker's MCP
endpoint. Two lanes were left out because they never reach the News Site:

- `positions`, the owner's private tracker of followed projects, and
- `patreon`, one Hungarian summary per paid post.

Both are delivered to their own Telegram topics only. Their digest rows carry
`site_published` and `email_sent` pre-marked, and nothing else leaves the Azure
state database. The owner now wants ChatGPT to read these two lanes as well as
the daily edition.

## Decision drivers

- ChatGPT must be able to read both lanes without the owner pasting them in.
- No new always-on service with public ingress, and no new database
  ([C-01](../requirements/constraints.md)).
- The private tracker and the paid-post summaries must not appear on the HTML
  site, in search, in push notifications or in the JSON API. A missed filter
  must not be able to publish them.
- Telegram delivery of both lanes must not depend on the connector.
- Merged shipped code deploys to Azure on its own, so the change must be
  harmless until the Worker side is migrated.
- Every new recipient of third-party-derived content is a data decision
  ([data classification](../security/data-classification.md)).

## Considered options

1. **An MCP server in Azure that reads the SQLite state directly.** Rejected: it
   is a new always-on service with public ingress, against
   [C-01](../requirements/constraints.md), and it would contend with the jobs
   for the state lease.
2. **New `kind` values in the Worker's existing `digests` table.** Rejected: it
   is the least code, but every existing site query (index, search, arc pages,
   push, JSON API) would have to remember to exclude them. One missed filter
   would publish the owner's portfolio tracker on the site.
3. **A second token and a second connector for the lanes.** Rejected: it would
   isolate a leak of one from the other, but it costs a fifth Worker secret and
   a second connector, and the same party, OpenAI, would hold both URLs anyway.
4. **ChatGPT reads Telegram.** Rejected: there is no connector for it, and it
   would need the owner's user session.
5. **A new table in the Worker, a new read-only MCP tool, and an opt-in runner
   push.** Chosen.

## Decision

Option 5.

- **Runner.** A new opt-in setting, `CONNECTOR_LANES`, a comma list of
  `positions` and `patreon`. The default is empty, which is off. A non-empty
  value without `SITE_PUBLISH_URL` is a startup error. It is a non-secret
  `app_env` value. Because merged shipped code reaches Azure automatically,
  default-off is what makes the merge safe before the Worker is migrated;
  turning it on is a manual Azure `app_env` change.
- **What is sent.** When a lane is enabled, each real post of that lane is
  flagged in a new SQLite column, `digests.connector_pending`, and sent with
  `PUT {SITE_PUBLISH_URL}/ingest/lane/<digest_id>` using the existing
  `x-ingest-key`. The Patreon first-run seed row and a positions quiet-window
  row are never sent. The PUT is an idempotent upsert by id. The flag is cleared
  on success. A failure leaves it set and makes that run exit non-zero, and the
  next run of the same lane retries. Telegram delivery is unaffected and is not
  blocked by a connector failure. `site_published` and `email_sent` stay
  pre-marked on these lanes exactly as before: they still never reach the HTML
  site or email.
- **Worker.** The posts are stored in a new D1 table, `lane_posts`, not in
  `digests`. No HTML route, no search (FTS) index, no arc page, no push
  notification and no `/api/v1` route reads that table. Only one new read-only
  MCP tool does: `list_lane_posts(lane, limit)`, with `limit` from 1 to 20
  (default 5), which returns full markdown bodies, newest first. The MCP server
  now has five read-only tools.
- **Authentication.** The same `MCP_TOKEN` and the same connector. No new
  secret. The ingest side uses the existing `INGEST_KEY`.

## Consequences

Positive:

- ChatGPT can read both lanes with one connector, and the daily-edition tools
  are untouched.
- A separate table keeps the lanes out of every existing site query by
  construction, not by a filter someone has to remember.
- Default-off makes the merge safe before the migration and the Worker deploy.
- A connector failure cannot block Telegram delivery, and a failed push is
  retried by the next run of the same lane.

Negative / accepted trade-offs:

- **The private tracker and the paid-post summaries now also rest in Cloudflare
  D1.** The copy is disposable: `state.db` stays authoritative. `lane_posts` is
  not pruned and is not backed up separately.
- **They are sent to OpenAI on request**, under the owner's consumer account, as
  daily-edition content already is.
- **A leaked `MCP_TOKEN` now exposes them as well as the daily editions.**
  Rotation is the mitigation, as in ADR 13.
- **Paid-post summaries reach a further recipient.** This is for the owner's
  personal use only, and it widens the circle beyond what the Patreon
  subscription implies.
- **Lane text is untrusted third-party-derived content entering ChatGPT's
  context**, the same class as in ADR 13
  ([RISK-015](../risks/architecture-risks.md)).
- **A second place to keep in step.** The runner's payload and the Worker's
  `lane_posts` schema are a contract between two deployables, as the existing
  ingest contract already is.
- **Two steps are unverified.** No `patreon` post has reached `lane_posts` yet,
  and ChatGPT has not been seen calling `list_lane_posts`. Until both happen the
  path is proven only up to the `positions` write.

## Risks

- [RISK-015](../risks/architecture-risks.md): extended. The connector now also
  serves the private tracker and the paid-post summaries, so a leaked token or
  an injected instruction reaches more sensitive content.

## Related

- Requirements: [C-01](../requirements/constraints.md)
- Architecture views: none changed. The model already has the runner publishing
  to the News Site and ChatGPT reading from it; this adds no element and no
  relationship.
- Other ADRs: amends
  [13. Serve the digest to ChatGPT through an MCP connector](0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md);
  builds on
  [4. Deliver through independent channels, and keep email implemented](0004-multi-channel-delivery.md)
  (the lanes keep their Telegram delivery; the connector is a reader path, not a
  channel)
- Source: `workers/news-site/README.md`, "MCP endpoint";
  `workers/news-site/migrations/0011-lane-posts.sql`; `digest/config.py`
  (`CONNECTOR_LANES`)
