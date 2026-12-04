# 18. Extend the MCP connector and remove the JSON API

Date: 2026-12-04

## Status

Accepted

Amends [13. Serve the digest to ChatGPT through an MCP connector](0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md):
the read-only JSON API it left deployed is removed, and with it the secret
`API_TOKEN`.

Amends [16. Serve the window digests through the MCP connector](0016-serve-the-window-digests-through-the-mcp-connector.md):
the connector grows from eight tools to thirteen (`serverInfo` version 0.5.0)
and also serves the weekly briefs. The token, the URL shape and the read-only
shape are unchanged.

Decided on 2026-12-04. Not merged and not deployed at the time of writing. No
call from ChatGPT to the new tools has been observed, and whether a ChatGPT
scheduled task can call the connector at all is still unverified. After the
Worker deploys, the leftover secret has to be deleted by hand
(`wrangler secret delete API_TOKEN`); that has not been done.

## Context

The owner uses the connector for ChatGPT briefings. A briefing starts from the
daily edition, then looks at the 6-hour windows and the two lanes. With the
tools of ADR 13, 15 and 16 that is many small calls, and the model has to guess
limits and dates to get a fair slice of what is new.

Observed gaps:

- **The weekly briefs are not served.** The runner already writes a weekly
  synthesis of the week's daily briefs to D1 `digests` as rows with
  `kind = 'weekly'`. No connector tool reads them.
- **No single "what is new" call.** A briefing needs the newest daily, the
  windows since it, and the newest lane posts. That is at least four calls.
- **No search.** The site has a full-text index (`digests_fts`), but the
  connector cannot use it, so older material is out of reach unless the owner
  pastes it in.
- **No cursor.** A list tool returns the newest N rows, so a client cannot ask
  for "only what came after the last row I saw".
- **Full objects are heavy.** Every full read carries the source list, which a
  briefing rarely needs.
- **Freshness is invisible.** `health` says whether today's daily edition is
  out, not whether a window is overdue.
- **The logs do not say which tool was called.** A failure cannot be told from
  the log line alone.

The read-only JSON API of
[ADR 13](0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md) has had
no consumer since that ADR: ChatGPT's browsing tool refuses the site's
hostnames. Its secret `API_TOKEN` was recorded once in a Cloudflare firewall
log, and the rotation ADR 13 called pending was never done.

## Decision drivers

- A briefing should take one or two calls, not a dozen.
- Saved ChatGPT prompts name the existing tools. Renaming or merging them
  breaks those prompts.
- The connector must stay read-only, with no schema, runner or ingest change.
- Fewer credentials and fewer routes are better for a single owner: a secret
  with no consumer is only exposure.
- The search must not become a second query language to maintain or a new way
  to inject SQL.

## Considered options

1. **Consolidate into generic `get_digest` and `list_digests` tools with a
   `kind` argument.** Rejected on 2026-12-04: it renames or removes tools that
   saved ChatGPT prompts use. It would also change descriptions ChatGPT picks
   tools by. Fewer tools is not worth that.
2. **Keep all eight tool names and add new ones beside them.** Chosen. The
   existing tools keep their names and behaviour; new arguments are optional.
3. **Move `MCP_TOKEN` into a header, or add OAuth.** Rejected for now. A header
   needs ChatGPT to offer header authentication for custom connectors. ADR 13
   found no such option on 2026-11-22, and that has not been checked again.
   OAuth was rejected again on 2026-12-04 as too heavy for one user. The token
   stays in the URL path until ChatGPT offers a header.
4. **List tools only, no composite tool.** Rejected: it leaves the many-call
   briefing as it is.
5. **Add `get_briefing`, one call for "what is new".** Chosen, with a
   `since_id` cursor.
6. **Search with `LIKE`.** Rejected: it scans every body and ranks nothing.
7. **Reuse the site's FTS5 index and its MATCH-string builder.** Chosen: the
   index exists, and the builder is the one sanitizer for user text, so there
   is no second one.
8. **Keep the JSON API and rotate `API_TOKEN`.** Rejected: nothing uses it.
   Removing it closes the route and the credential, and rotation becomes moot.

## Decision

Options 2, 5 and 7, and the removal of the JSON API.

The connector has thirteen read-only tools, in `tools/list` order:
`health`, `get_daily_latest`, `get_daily_by_date`, `list_daily_editions`,
`get_window_latest`, `list_window_digests`, `get_window_by_id`,
`get_weekly_latest`, `list_weekly_digests`, `get_weekly_by_id`,
`get_briefing`, `search_digests` and `list_lane_posts`.

- **Weekly tools.** Three tools that mirror the window tools, over rows with
  `kind = 'weekly'`. `list_weekly_digests` takes `limit` 1-12, default 4.
  The object has `edition_type: "weekly"` and `edition_id: "weekly-<id>"`.
- **`get_briefing`.** One call: freshness, the newest daily edition, the
  windows since it (at most four, with a truncation flag), and the newest two
  posts per lane. It returns `next_since_id`, which the client stores and
  passes back as `since_id` next time.
- **`search_digests`.** Full-text search over the FTS5 index. `query` is
  required (1-200 characters); `days` 1-365 (default 30), `kind` and `limit`
  1-10 (default 5) are optional. It returns summaries and a plain-text snippet,
  never a body or the sources.
- **`since_id`.** Optional on the four list tools: only rows with a greater id,
  still newest first. Ids are assigned in ingest order and never reused, while
  `created_at` of daily and weekly rows can be backfilled.
- **`include_sources`.** Optional on the six full reads. Default true, so
  existing calls are unchanged. `get_briefing` defaults it to false.
- **`health`** gains freshness keys: the newest window and weekly, and whether
  a window is overdue (none, or older than 7 hours).
- **Logging.** The MCP log line gains the tool name and whether the result was
  an error. It is added only after the name matched a known tool. It never
  carries arguments, the query, the token or the URL.
- **New tool errors:** `invalid_since_id`, `invalid_argument`, `invalid_query`,
  `invalid_days`, `invalid_kind`.
- **JSON API removed.** The `/api/v1` routes and `apiTokenMatches` are gone,
  and every `/api/v1/…` path is now the uniform 404. `robots.txt` drops the
  `ChatGPT-User` allowance and disallows everything for every agent. The Worker
  holds three secrets (`SITE_TOKEN`, `INGEST_KEY`, `MCP_TOKEN`), not four.

There is no runner, ingest or D1 schema change and no new secret.

## Consequences

Positive:

- A briefing is one `get_briefing` call, then a cheap `since_id` call next
  time. Saved prompts that use the old tools still work.
- The weekly briefs and the archive become readable: full reads can drop the
  source list, and search reaches older material.
- Removing `/api/v1` closes one route and one credential, including the one
  that had leaked into a log.
- The tool name in the log line shows which tool failed.

Negative / accepted trade-offs:

- **Thirteen similar tools are a longer list for the model to choose from.**
  That is the price of keeping the old names. The descriptions say which tool
  to prefer for a briefing.
- **A leaked `MCP_TOKEN` now also reads every weekly brief and can search the
  whole archive** (every daily, window and weekly digest), not only what a
  client already knew to ask for. Rotation is still the only cut-off.
- **The tool name is new retained data in the Worker log.** It carries no
  content: no argument, query, token or URL is logged.
- **`MCP_TOKEN` stays in the URL path**, stored by OpenAI, until ChatGPT offers
  header authentication for custom connectors.
- **Search takes user text into an FTS5 `MATCH`.** The builder and a bound
  parameter keep it out of the SQL, and a query that FTS rejects becomes a tool
  error rather than an internal one.
- **Unverified.** Nothing is merged or deployed, ChatGPT has not been seen
  calling the new tools, and it has to refresh the connector to list them.
- **The leftover `API_TOKEN` stays in Cloudflare until it is deleted by hand.**
  The code no longer reads it, so it is only a stale secret. That has not been
  done.

## Risks

- [RISK-015](../risks/architecture-risks.md): extended. A leaked token or an
  injected instruction now reaches the weekly briefs and the search results as
  well. The pending `API_TOKEN` rotation in that record is superseded by the
  removal.

## Related

- Requirements: [C-01](../requirements/constraints.md)
- Architecture views: the descriptions of ChatGPT and of the News Site
  changed. No element or relationship was added. The affected views were
  exported and looked at on 2026-12-04; the
  [view register](../README.md) records at what scale.
- Other ADRs: amends
  [13. Serve the digest to ChatGPT through an MCP connector](0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md)
  and
  [16. Serve the window digests through the MCP connector](0016-serve-the-window-digests-through-the-mcp-connector.md);
  follows
  [15. Serve the positions and patreon lanes through the MCP connector](0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md)
- Source: `workers/news-site/README.md`, "MCP endpoint";
  `workers/news-site/src/mcp.js`
