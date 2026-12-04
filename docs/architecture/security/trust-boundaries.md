## Trust Boundaries

See the **Security** view (if registered) in
[`../workspace.dsl`](../workspace.dsl) for the modelled version; the group
boundaries below match those declared in
[`../model/containers.dsl`](../model/containers.dsl) and
[`../model/deployment.dsl`](../model/deployment.dsl) — "Azure subscription (private)"
and "Cloudflare edge (internet-facing)".

```text
  Third-party sources (Telegram, X, Patreon,        [outbound only —
  Polymarket, Hacker News, RSS feeds)                        nothing here ever
        ^                                                    calls in]
        | (1) collection: outbound HTTPS/MTProto,
        |     personal-account credentials
        |
  Egress Proxy (a Worker) sits on the path to
  Polymarket only, shared key  [(1a)]
        ^
        |
  ============ Azure subscription boundary ===========================
  Owner's subscription, one region (West Europe)            [A-04]
  Digest Runner  --(2) Blob state, lease-->  State Database (state.db bundle)
        |
        | (3) delivery: outbound HTTPS
        v
  ============ Internet =============================================
        |                                  |
        v                                  v
  Telegram Bot API                 SMTP relay (implemented,
  (TL;DR ping)                      disabled on the live host)
        |
        | (4) publish: outbound HTTPS, shared-secret ingest
        v
  ============ Cloudflare edge boundary ==============================
  News Site (Worker)  <-- (5) reader and MCP traffic,
        |                  capability-token auth (ChatGPT reads via MCP)
        |
        v
  Site Database (D1) — disposable rendering copy
```

A second, unrelated set of crossings moves code and configuration, not
digest data — see "Delivery tooling" below.

### Boundaries

| # | Boundary | Direction | What crosses it | Control |
|---|---|---|---|---|
| 1 | Third-party sources ↔ Azure subscription | Outbound only, from the job | Telegram messages (MTProto), X notifications, Patreon posts (HTTPS + cookie), Hacker News stories, RSS entries, and, through boundary 1a, Polymarket prices | Personal-account credentials held by the Digest Runner; nothing here ever accepts an inbound connection ([C-02](../requirements/constraints.md), [C-03](../requirements/constraints.md)) |
| 1a | Digest Runner → Egress Proxy → Polymarket | Outbound from the job to a Cloudflare Worker, which relays to Polymarket | Polymarket market-price requests. The proxy returns only content-type and body | A shared key in an `x-proxy-key` header, compared timing-safely; hardcoded upstream, GET only, path allowlist. The Worker is internet-reachable on workers.dev, outside this repository's Terraform ([ADR 10](../decisions/0010-route-blocked-collectors-through-egress-proxies.md)) |
| 2 | Digest Runner ↔ State Database | Within the subscription, between the job and the runtime storage account | Collected items, cursors, digests, delivery flags, the live X cookie jar, as immutable state generations (a bundle, or a snapshot of content-addressed chunks) restored to the job's local disk and checkpointed back | The runner's user-assigned managed identity holds Blob Data Contributor on the runtime container only; shared-key access is disabled, so no key opens the account. An exclusive Blob lease on the manifest admits one run at a time, and a run that cannot prove it still holds the lease is killed. `state.db` itself is opened on the job's local disk, never over a network share |
| 3 | Digest Runner → internet (summarization/delivery) | Outbound only, from the job | The window's collected text, sent to `codex exec` and so to OpenAI, under the owner's ChatGPT account and its data controls; not pinned to the EU. There is no fallback provider and no Entra token exchange ([ADR 17](../decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md)). The rendered digest, sent to the News Site, Telegram, and (if enabled) SMTP | TLS on every leg. The model call authenticates with the Codex login restored from Key Vault, and the control at this boundary is the agent lockdown: the prompt holds scraped text, so `codex exec` runs read-only in an empty directory with its shell and other tools disabled and receives only `PATH`, `HOME` and `CODEX_HOME`. `SITE_INGEST_KEY` / `TELEGRAM_NOTIFY_BOT_TOKEN` / SMTP credentials authenticate the Runner to each destination |
| 4 | Digest Runner → News Site | Outbound only, from the job | One digest per `PUT /ingest/:id` call: `tldr`, `body_html`/`body_md` (pre-sanitized), counts, optional Hungarian fields, topics, deltas, provenance, arc-context primers. When `CONNECTOR_LANES` is set, also one `positions` or `patreon` post per `PUT /ingest/lane/<digest_id>` call, stored in a separate table ([ADR 15](../decisions/0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md)) | `x-ingest-key` header, hash-then-`timingSafeEqual` compare, fails closed if unset. The News Site has no corresponding path back into the subscription or `state.db` |
| 5 | Public internet ↔ News Site | Inbound to Cloudflare, outbound response | Two surfaces, each behind its own path token: reader HTTP requests and rendered HTML pages (`/t/<SITE_TOKEN>/…`); and a read-only MCP endpoint (`POST /mcp/<MCP_TOKEN>`), which the owner's ChatGPT reaches on the workers.dev hostname so the zone's bot challenges and path-logging firewall events do not apply ([ADR 13](../decisions/0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md)). Daily-edition content therefore also reaches OpenAI, on request, and, since 2026-12-02, so do the `positions` and `patreon` lane posts, through a fifth tool, `list_lane_posts` ([ADR 15](../decisions/0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md)). The 6-hour window digests join them through three more tools ([ADR 16](../decisions/0016-serve-the-window-digests-through-the-mcp-connector.md)). [ADR 18](../decisions/0018-extend-the-mcp-connector-and-remove-the-json-api.md) adds the weekly briefs and full-text search (decided 2026-12-04, not yet deployed) and removes the JSON API that was a third surface | A capability token in the URL path on each surface; a wrong token 404s indistinguishably from any other unknown path, for every method. `Referrer-Policy: no-referrer`, `Cache-Control: private, no-store`, `X-Robots-Tag: noindex, nofollow` on every HTML response (`workers/news-site/README.md`, "Trust model" and "MCP endpoint"). The MCP tools only read; logs carry method and status, and with ADR 18 the tool name and whether it failed, never the arguments, the query, the token or the URL |
| 6 | News Site ↔ Site Database (D1) | Local to Cloudflare's platform | Digest rows, arc-context primers, push subscriptions, lane posts (read only by the MCP `list_lane_posts` tool) | Cloudflare D1 binding; no external access path. D1 is a disposable rendering copy — `state.db` in Azure Blob Storage is the system of record ([`../data/data-architecture.md`](../data/data-architecture.md)) |

### What never crosses a boundary

- Nothing in the Azure subscription accepts an inbound connection from the
  internet: the jobs have no ingress, and the storage accounts and the digest
  Key Vault are reached only with an Entra identity. Every source relationship
  in boundary 1 and every delivery relationship in boundaries 3–4 is initiated
  by the Digest Runner, outbound ([A-04](../requirements/assumptions.md)).
- The News Site has no write path into `state.db` and no credential that
  would let it reach the Azure subscription. Ingest is one-directional:
  runner → site.
- The reader capability token (`SITE_TOKEN`) authenticates only to the News
  Site. It is never sent to, or accepted by, the Digest Runner, Telegram, or
  any collection source.

### Where a boundary is weaker than it looks

- **The capability token is not a secret to every system that touches it.**
  It appears in the URL path, so it lands in Cloudflare's own request logs
  and traces (`workers/news-site/wrangler.jsonc`'s `observability` block),
  in a reader's browser history, and — since the PWA shell shipped — in an
  installed shortcut's `start_url` and the service worker's own registered
  scope. This is accepted, not overlooked: the account has one operator, and
  `Referrer-Policy: no-referrer` is what stops the token leaking onward to a
  third-party site through an outbound citation link.
- **The MCP token is held by a third party.** OpenAI stores the connector URL,
  so it holds `MCP_TOKEN`, and the digest text it fetches is untrusted
  content in ChatGPT's context ([RISK-015](../risks/architecture-risks.md)).
  Since [ADR 15](../decisions/0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md) the same token also opens the private positions tracker and
  the paid-post summaries; `CONNECTOR_LANES` has enabled them since 2026-12-02.
  [ADR 16](../decisions/0016-serve-the-window-digests-through-the-mcp-connector.md)
  adds every 6-hour window digest to what the token opens (deployed 2026-12-04).
  [ADR 18](../decisions/0018-extend-the-mcp-connector-and-remove-the-json-api.md)
  adds the weekly briefs and full-text search over every digest to what the
  token opens (decided 2026-12-04, not yet deployed).
  Rotation is the only cut-off. `API_TOKEN` also appeared once in a Cloudflare
  firewall-log request path on the custom domain. ADR 18 removes the JSON API
  that used it, so the rotation is superseded; the leftover secret is deleted
  by hand after the deploy, which has not been done.
- **The Polymarket proxy is internet-reachable.** The Worker answers on
  workers.dev and is guarded by a shared key, a hardcoded upstream, GET only and
  a path allowlist. The Reddit Worker and homelab proxy are gone
  ([ADR 12](../decisions/0012-retire-reddit-collection.md)).
- **The Azure boundary (A-04) is an identity boundary, not a network one.**
  The jobs have no listener, but the storage accounts and the digest Key
  Vault answer on their public endpoints to anyone holding a valid Entra
  token with a role assignment; the repository declares no private endpoint or
  network rule, and no intrusion detection of its own. Access control is the
  role assignments on the runner and backup-writer identities and the
  owner's own Entra account, which this repository cannot monitor.
- **Delivery tooling crosses a different boundary than any digest run.** A
  release (`git tag` → GitHub Actions → GHCR → a Renovate-merged image pin →
  `azure-deploy` → Azure) moves code and job configuration, not digest
  content. It authenticates to Azure with OIDC federation from GitHub
  environments restricted to `main`, holding no stored cloud credential, and
  Azure pulls the image with a read-only token kept in the digest Key Vault.
  There is no SSH or Ansible path. See
  [`../model/people-systems.dsl`](../model/people-systems.dsl) for those
  relationships; they are modelled separately from a digest run on purpose.
- **The deploy path runs in public.** The repository and its workflow logs are
  readable by anyone. Plan logs mask the job settings' values, the Terraform
  inputs reach the plan job as masked environment secrets (since 2026-12-02),
  not variables, and secrets are Key Vault references, never Terraform
  inputs. The short-lived plan artifact is the exception: it holds the
  nonsecret settings in clear until the plan is applied, at most a day
  ([RISK-012](../risks/architecture-risks.md)).

### Rules

- No component outside the Digest Runner and the State Database reads
  `state.db` directly; every other consumer of digest content goes through
  the News Site, Telegram, or e-mail.
- The News Site's three secrets (`SITE_TOKEN`, `INGEST_KEY`, `MCP_TOKEN`)
  stay independent: compromising a reader-facing token must never
  grant ingest write access or another surface, and vice versa.
- Support for a new collection source only ever adds an outbound
  relationship from the Digest Runner; it must never require ingress on the
  job.
