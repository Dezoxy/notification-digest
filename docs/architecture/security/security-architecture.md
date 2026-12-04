## Security Architecture

Scope: the security posture of the notification-digest system — a single-owner
service with one operator, one reader, and no other users
([C-01](../requirements/constraints.md)). There is no security team, no SOC,
and no on-call rotation; the controls below are what a solo operator maintains
by hand, not an enterprise baseline.

### What is exposed

Exactly one container in this system accepts inbound traffic from the public
internet: the **News Site**, a Cloudflare Worker. Everything else — the Digest
Runner, the State Database — lives in the owner's Azure subscription, in one
region (West Europe), and exposes no listener
([A-04](../requirements/assumptions.md)). The Digest Runner never listens on a
port; it is a finite Azure Container Apps job that starts on a cron schedule,
makes only outbound connections (to Telegram, X, Patreon, Polymarket,
Hacker News, RSS feeds, the Codex CLI (which calls OpenAI), the News
Site, and optionally an SMTP relay), and exits. Polymarket is
reached through the owner's own Egress Proxy (a Cloudflare Worker) rather than
directly ([ADR 10](../decisions/0010-route-blocked-collectors-through-egress-proxies.md)).
Reddit was retired on 2026-10-23 ([ADR 12](../decisions/0012-retire-reddit-collection.md)). The digest ran on a
homelab VM until 2026-10-08; that VM no longer runs it. See [trust-boundaries.md](trust-boundaries.md) for the
boundary-by-boundary detail and the model in
[`../model/containers.dsl`](../model/containers.dsl).

The Polymarket proxy is the one other internet-reachable part of the collection
path. It sits outside this system's model and Terraform (the owner's `toom-edge`
repository, deployed on workers.dev). It is not an open relay: it has a
hardcoded upstream, GET only, a path allowlist and a timing-safe shared key.

The News Site itself has no login and no Cloudflare Access in front of it. Its
reader-facing routes sit under an unguessable capability token in the URL path
(`/t/<SITE_TOKEN>/…`), not behind an identity check — see "Who authenticates
to what" below.

### Who authenticates to what

| Actor / caller | Authenticates to | Mechanism | What it grants |
|---|---|---|---|
| Digest Runner | Telegram | MTProto, `TG_SESSION` (Telethon `StringSession`) — the owner's own **personal account**, not a bot | Read access to the owner's own groups/channels; also used to send relay forwards |
| Digest Runner | Telegram Bot API | `TELEGRAM_NOTIFY_BOT_TOKEN` | Send-only access to post the TL;DR digest and section links into the owner's chat/topics |
| Digest Runner | X | `X_COOKIES_PATH` / `X_COOKIES` (owner's session cookie), via `twifork` (twikit fork) | Read access to the owner's own notifications timeline. Unofficial API; no sanctioned alternative exists at this tier ([C-03](../requirements/constraints.md)) |
| Digest Runner | Polymarket, through `polymarket-proxy` | `POLYMARKET_PROXY_KEY` in an `x-proxy-key` header | Read access to market prices over `/markets` only; no account credential is involved. polymarket.com is ISP-blocked in Hungary |
| Digest Runner | Patreon | `PATREON_SESSION_COOKIE` (owner's own paid-tier session) | Read access to one campaign's paid-tier posts |
| Digest Runner | Codex CLI | The Codex login (`auth.json`), kept as one Key Vault secret and restored into `CODEX_HOME` for each job that calls the model. The `codex exec` subprocess receives only `PATH`, `HOME` and `CODEX_HOME`. No API key exists ([ADR 17](../decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md)) | Summarizes each window on the owner's flat-fee ChatGPT subscription ([C-08](../requirements/constraints.md)). The login is an account-wide credential, not one limited to model calls. The runner has Key Vault Secrets Officer on that one secret, because the CLI rewrites the login when it refreshes its tokens |
| Digest Runner | News Site | `SITE_INGEST_KEY` sent as the `x-ingest-key` header on `PUT /ingest/:id` | Write-only: upsert one digest by id. Compared with hash-then-`timingSafeEqual`; the Worker fails closed (401) if the key is unset |
| Digest Runner | SMTP relay | `SMTP_USER` / `SMTP_PASSWORD` | Sends the digest as e-mail. Implemented and still the default, but disabled in production |
| Digest Runner | Azure Blob state, digest Key Vault | The runner's user-assigned managed identity (`notification-digest-runner`); Entra RBAC on the runtime container and on the digest Key Vault. Shared-key access to the storage accounts is disabled | Reads and writes the runtime state bundle and holds the Blob lease; resolves the Key Vault references that become job secrets. A separate backup-writer identity, attached only to the `backup` job, writes the independent backup account ([ADR 8](../decisions/0008-isolate-digest-azure-state-and-secrets.md)) |
| ChatGPT (owner's account, on request) | News Site MCP endpoint | `MCP_TOKEN` in the path of `POST /mcp/<MCP_TOKEN>`, set in the connector as "No authentication" ([ADR 13](../decisions/0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md)) | Read access to the daily editions and, since 2026-12-02 (`CONNECTOR_LANES` is set), the `positions` and `patreon` lane posts, through read-only tools; no write ([ADR 15](../decisions/0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md)). The 6-hour window digests are readable through three more ([ADR 16](../decisions/0016-serve-the-window-digests-through-the-mcp-connector.md)). [ADR 18](../decisions/0018-extend-the-mcp-connector-and-remove-the-json-api.md) adds the weekly briefs, a briefing tool and full-text search over every digest, thirteen tools in all (decided 2026-12-04, not yet deployed). OpenAI stores the connector URL, so it holds the token |
| Reader (owner) | News Site | Possession of the full URL, `https://…/t/<SITE_TOKEN>/…` | Read access to the whole digest archive. No account, no password — the token in the path **is** the authorization |
| GitHub Actions deploy workflows | Azure (Terraform plan and apply) | Azure OIDC federation from the `azure-plan` and `azure-production` environments, both restricted to `main`; no stored cloud credential and no SSH path | Plans and applies the app-owned stack in `infra/azure/`; cannot read secret values, which are never Terraform inputs ([ADR 7](../decisions/0007-run-digest-as-azure-jobs.md)) |
| Azure Container Apps | GHCR | A read-only pull token held in the digest Key Vault | Pulls the pinned, versioned runtime image |

Three secrets on the News Site are deliberately independent, so that a leak of
one grants nothing over another: `SITE_TOKEN` (reader capability, embedded
in the URL), `INGEST_KEY` (write credential, sent only by the Digest
Runner, never shown to a reader) and `MCP_TOKEN` (read-only MCP endpoint, held
by ChatGPT's connector; it also opens the lane posts, the window digests and,
with ADR 18, the weekly briefs and full-text search). The fourth secret,
`API_TOKEN`, belonged to the JSON API that [ADR 18](../decisions/0018-extend-the-mcp-connector-and-remove-the-json-api.md)
removes; the Worker no longer reads it, and the leftover value is deleted by
hand after the deploy (not done yet). The path tokens are
compared with the same hash-then-`timingSafeEqual` pattern in `workers/news-site/src/auth.js`.

### Secret flow

Every runtime secret this system uses reaches the container as an environment
variable at start, through a Key Vault reference on the job that the runner's
managed identity resolves from the dedicated digest Key Vault
([C-06](../requirements/constraints.md)). No deploy tool injects a secret and
no secret value is a Terraform input; the secret values are copied into the
vault by a separate, reviewed operator tool
([ADR 8](../decisions/0008-isolate-digest-azure-state-and-secrets.md)). None is
ever committed, baked into the runtime image, or passed as a build argument —
[`Dockerfile`](../../../Dockerfile) copies only application code and prompt
templates. `digest/config.py` is the **only** module in the codebase allowed
to read `os.environ`; every other module receives values passed in, and its
own error messages are written to name the offending variable without ever
echoing its value.

Secrets in play, by where they end up:

- **Personal account sessions/cookies** (`TG_SESSION`, X/Patreon
  cookies): the sharpest secret class in
  this system — see "What is deliberately absent" below. The Telegram session
  is a Key Vault secret; the X cookie jar lives in the runtime Blob state
  instead (see below).
- **The News Site's own secrets** (`SITE_TOKEN`, `INGEST_KEY`,
  `MCP_TOKEN`): set with
  `wrangler secret put`, never in `wrangler.jsonc` or source.
- **The SMTP password, the GHCR pull token**: standard service-style
  credentials, all Key Vault-sourced.
- **The Codex login** is the exception to "service-style": it is a file that
  the CLI rewrites on every token refresh, and it is valid for the owner's whole
  ChatGPT account. It is the Key Vault secret `digest-codex-auth`. The runner
  keeps Secrets User on the vault and has Secrets Officer on that one secret.
  A job that calls the model restores it after it holds the state lease and
  stores a changed file back as a new version before it releases the lease, so
  one login serves all seven such jobs without two jobs refreshing it at once
  ([Codex login](../../azure-migration.md#codex-login)).
- **Deploy-time exposure in a public repository.** The repository and its
  workflow logs are world-readable. Plan and apply logs print the plain job
  settings as `(sensitive value)`, because `infra/azure/main.tf` marks their
  values sensitive, and Key Vault references never put a secret value in a plan.
  The Terraform inputs reach the plan job as masked environment secrets since
  2026-12-02, not as variables, which the runner echoes unmasked.
  The short-lived `azure-plan-*` artifact is a documented residual exposure:
  its variables file and binary plan hold the nonsecret settings in clear while
  it exists, and it is deleted once the plan is applied, or after one day at most
  ([Public repository](../../azure-migration.md#public-repository)).
- **No API key exists, and the agent is locked down.** `codex exec` is a coding
  agent, and its prompt is built from scraped Telegram and X text. The
  controls are in `digest/codex_cli.py`: a read-only sandbox, an empty
  temporary working directory, no user config or rules, an ephemeral session,
  web search off except in the verification call, and the shell, browser,
  computer, apps, plugins and memory features disabled by name. With no shell,
  the agent has no tool to read `auth.json`. The subprocess environment
  allowlist (`codex_subprocess_env`) passes `PATH`, `HOME` and `CODEX_HOME`
  only: no secret and no managed-identity endpoint reach it. That is also a
  billing control, because no key can move a call to paid API billing, and
  Terraform rejects `OPENAI_API_KEY`, `CODEX_API_KEY`, `CODEX_ACCESS_TOKEN`,
  `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` as secret names. Errors and
  logs never carry CLI output. Observed since 2026-12-04: scheduled digests on
  the Azure jobs, and the restore of the login from the real vault. Not yet
  observed: a refreshed login stored back (tested with a fake vault only).
  Decision: [ADR 17](../decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md).

At rest, one secret persists as a plain file rather than only living in
process memory: the X cookie jar. The collector rewrites it as the session
refreshes (`digest/collectors/x.py`, `persist_cookies`) on the job's ephemeral
local disk, and each run checkpoints it, with `state.db`, as an immutable
state generation (a bundle, or the aux stream of a chunked snapshot) in the
runtime storage account's private Blob container. That
container is the canonical copy; there is no second seed in the vault. The
storage accounts have shared-key access disabled, so the only way in is a role
assignment on the runner or backup-writer identity. A daily backup copy of the
bundle lands in a separate account in a separate resource group. `.gitignore`
excludes `*cookies*.json` and `*.session` repository-wide as a backstop, not
because either is expected to appear in a working tree.

### Content-integrity control: the link allowlist

The summarizer's output is treated as untrusted before it is published. Two
independent controls sit between a model's markdown and a rendered page:

- **HTML sanitization.** `digest/emailer.py` runs the converted HTML through
  `nh3` (a Rust/Ammonia-based sanitizer) before it is stored or sent. The News
  Site never re-sanitizes `body_html`/`body_html_hu` on ingest — they are the
  only fields it inserts into a page without escaping, on the explicit
  assumption that the app already cleaned them
  (`workers/news-site/README.md`, "Trust model").
- **Anchor provenance.** `_enforce_anchor_provenance`
  (`digest/emailer.py`) unwraps any link in the sanitized HTML whose `href`
  is not one of the URLs actually collected for that digest (or, for a
  daily/weekly synthesis, re-derived from the window digests it summarizes —
  `get_daily_allowed_urls` / `get_weekly_allowed_urls` in
  `digest/state.py`). A model that fabricates or misattributes a citation
  produces plain text, never a live link.

This matters specifically because the content being defended against is the
model's own output, not an external attacker's input — the closest thing this
system has to an LLM-output sanitization boundary.

### What is deliberately absent, and why

This system runs no WAF, no intrusion detection, no SIEM, no automated key
rotation, and no MFA on any of its cookie/session-based collector
credentials. None of these are gaps waiting to be filled; each follows from
[C-01](../requirements/constraints.md) (one owner, one operator, one reader):

- **No WAF / rate limiting beyond what Cloudflare provides by default** in
  front of the News Site — there is no team to tune one, and the site's
  actual access control is the capability token, not request filtering.
- **No SIEM or centralized alerting on auth events** — a compromised
  Telegram/X/Patreon session surfaces only as a collector auth
  failure in the run's own logs, or not at all, if the attacker uses the
  session quietly. This is a known, accepted blind spot, not a monitored one.
- **No automated secret rotation.** Every secret above is rotated by hand,
  on the owner's own schedule or on suspected compromise. The News Site's
  key-rotation runbook (`workers/news-site/README.md`, "Key rotation") is the
  only rotation procedure that exists in writing.
- **No MFA on the collector sessions**, because none of Telegram's MTProto
  user sessions, X's cookie auth, or Patreon's session cookie expose an MFA
  step to a long-lived, non-interactive
  session — this is a property of the accounts being used unofficially, not
  a control this system chose to skip.

### The sharpest risk: account-level compromise, not credential rotation

Every collection secret in this system (`TG_SESSION`, the X/Patreon
cookies) authenticates as the **owner's own personal account**
([C-02](../requirements/constraints.md)), not a service principal or a bot.
Losing one of these secrets is an account takeover, not a service-credential
rotation: the blast radius is whatever that personal account can do (read the
owner's DMs and groups, post as the owner, in X's and Patreon's cases spend
the owner's own subscription standing), and recovery may require the
account's own recovery flow rather than issuing a new key. `twifork`'s pin
policy ([`../decisions/0001-pin-unofficial-x-client.md`](../decisions/0001-pin-unofficial-x-client.md))
exists partly because of this: an unaudited dependency bump touching the
authentication path is a materially worse event here than in a system backed
by rotatable service credentials.

See [trust-boundaries.md](trust-boundaries.md) for where these secrets travel
and [data-classification.md](data-classification.md) for how the content they
unlock is classified and where it ends up.

### Open points

- The Polymarket proxy endpoint is reachable from the internet with only a
  shared key in front of it ([ADR 10](../decisions/0010-route-blocked-collectors-through-egress-proxies.md)).
- The X and Patreon collectors both depend on an unofficial,
  ToS-violating access path the owner has explicitly accepted the risk of
  ([C-03](../requirements/constraints.md),
  [A-02](../requirements/assumptions.md),
  [A-06](../requirements/assumptions.md)); neither has an
  official fallback if access is revoked.
- No detection exists inside this system for a compromised Azure subscription,
  deployment identity or GitHub environment — that assumption is carried by
  the owner's Entra account and the repository's `main` protection, not by
  anything the runtime does ([A-04](../requirements/assumptions.md)).
- The `azure-plan-*` artifact of a public repository holds nonsecret settings
  (personal identifiers among them) in clear until the plan is applied. Closing
  that gap means encrypting the artifact; it is recorded as
  [RISK-012](../risks/architecture-risks.md).
