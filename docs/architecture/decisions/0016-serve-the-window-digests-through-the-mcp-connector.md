# 16. Serve the window digests through the MCP connector

Date: 2026-12-04

## Status

Accepted

Amends [13. Serve the digest to ChatGPT through an MCP connector](0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md):
the connector, its token and its read-only shape are unchanged, but it now also
serves the 6-hourly window digests, through three more tools.

Decided on 2026-12-04. Deployed the same day: the merge of
[PR #352](https://github.com/Dezoxy/notification-digest/pull/352) at 07:24 UTC
was followed by the Worker's automatic deploy at 07:25 UTC. Not yet observed:
any call from ChatGPT to the new tools. ChatGPT has to refresh the connector
before it lists them.

## Context

[ADR 13](0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md) lets the
owner's ChatGPT read the daily edition. The daily edition is a synthesis of the
window digests: the runner produces one at 00, 06, 12 and 18 UTC, and they are
stored in D1 `digests` as rows with `kind = 'window'`. Those rows were already
in D1 and are already shown on the token-gated HTML site, but the connector
exposes none of them. The owner now wants ChatGPT to read the 6-hour digests
during the day, not only the evening synthesis.

## Decision drivers

- ChatGPT must be able to read intra-day windows without the owner pasting them
  in.
- The existing daily tools and their descriptions must not change: ChatGPT
  chooses tools by those descriptions.
- A day of windows must stay cheap to browse, so a listing must not carry full
  bodies.
- No change to the runner, the ingest contract, the D1 schema or the secrets.

## Considered options

1. **Leave the connector daily-only.** Rejected: the owner wants intra-day
   reads.
2. **A generic `kind` parameter on the existing daily tools.** Rejected: it
   changes the contract and the descriptions of tools ChatGPT already relies on.
3. **Three window tools that mirror the daily ones.** Chosen.

## Decision

Option 3. Three read-only tools on `POST /mcp/<MCP_TOKEN>`, over D1 `digests`
rows with `kind = 'window'`:

- `get_window_latest`: the newest window digest, as a full object.
- `list_window_digests`: `{limit?: 1-12, default 4}`, newest first, returning
  summaries without `content` or `sources`, so a day of windows stays cheap.
- `get_window_by_id`: `{digest_id}`, one full window digest.

The object has the shape of the daily edition object, with
`edition_type: "window"` and `edition_id: "window-<digest_id>"`. The MCP server
now has eight read-only tools (`serverInfo` version 0.4.0).

There is no `/api/v1` route, no runner or ingest change, no D1 schema change and
no new secret. The same `MCP_TOKEN` and the same connector apply.

## Consequences

Positive:

- ChatGPT can read any window of the day, and the daily tools are untouched.
- Nothing has to be migrated or configured on the Azure side.
- Listing summaries keeps a day of windows cheap; the full body is one
  `get_window_by_id` call.

Negative / accepted trade-offs:

- **A leaked `MCP_TOKEN` now also reads every window digest.** Rotation is the
  mitigation, as in ADR 13.
- **More third-party-derived text can enter ChatGPT's context**, at finer
  granularity than the daily edition
  ([RISK-015](../risks/architecture-risks.md)). The risk is widened, not new.
- **Same recipient and classification, finer granularity.** OpenAI already
  receives the daily edition under ADR 13, and window bodies are Internal
  digest bodies like the daily one
  ([data classification](../security/data-classification.md)). This is not a
  new data category, unlike the lanes in ADR 15.
- **Three more tools in ChatGPT's tool list.** The connector has to be refreshed
  in ChatGPT before they appear.
- **Unverified.** The tools are not deployed and ChatGPT has not been seen
  calling them.

## Risks

- [RISK-015](../risks/architecture-risks.md): extended. A leaked token or an
  injected instruction now reaches the window digests as well.

## Related

- Requirements: [C-01](../requirements/constraints.md)
- Architecture views: the description of ChatGPT and the label of its arrow to
  the News Site changed to name the window digests. No element or relationship
  was added.
- Other ADRs: amends
  [13. Serve the digest to ChatGPT through an MCP connector](0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md);
  follows
  [15. Serve the positions and patreon lanes through the MCP connector](0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md)
  (the lanes use a separate table; the window digests are already in `digests`)
- Source: `workers/news-site/README.md`, "MCP endpoint"
