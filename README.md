# digest

A personal notification-digest service. It collects new messages from the
owner's own Telegram groups and new notifications from the owner's own
X/Twitter account, summarizes what's new with the Codex CLI, and delivers a single
digest every six hours. Delivery is multi-channel: a Telegram TL;DR ping and
a published news-site entry are the live channels, and email — the original
and still-implemented channel — is disabled on the owner's deployment.
Telegram collection uses the official MTProto API (Telethon). X collection
uses `twifork` (a maintained fork of the dead `twikit`, still imported as
`twikit`), an unofficial scraper driven by a cookie session — this carries
ToS and account-ban risk, which the owner has explicitly accepted.

## About this project

A personal project published as-is, not a supported product. Issues and pull
requests are welcome but handled best-effort, with no response-time promise.
The X collector uses an unofficial cookie-session client and only runs when
`X_ENABLED` is set; it may violate X's terms. The owner accepted that risk for
their own accounts, and anyone who runs it accepts their own. Report security
issues privately, as described in [SECURITY.md](SECURITY.md).

## Architecture

```
Telegram (Telethon) ─┐                                              ┌─> Telegram TL;DR ping
X/Twitter (twifork)  │                                              │
RSS / news feeds     ├─> collectors ─> SQLite state ─> Codex ───────┼─> news site (workers/news-site/)
Polymarket           │                  (items, cursors, summarize  │
Hacker News         ─┘                    digests, deltas, + trans- ├─> SMTP email (implemented,
                                          arc keys/context)  late   │   disabled on the deployment)
                                                                    └─> markdown archive

Patreon or Club ─────────┐
Telegram/X/keyword       ├─> own run ─> Codex ─> its own Telegram topic
  position matches ──────┘             (never the site — see below)
```

Each run mode has its own scheduled Azure Container Apps job (the cron
schedules are declared in `infra/azure/main.tf`):

| Mode | Command | Cadence | Input | Telegram topic |
|---|---|---|---|---|
| window | `python -m digest` | every 6h (00/06/12/18 UTC) | raw items | TL;DR |
| daily | `python -m digest daily` | 20:30 Budapest | that day's window digests | daily |
| weekly | `python -m digest weekly` | Sun 21:45 Budapest | the week's daily briefs | weekly |
| patreon | `python -m digest patreon` | hourly (:50) | one paid post each | patreon |
| positions | `python -m digest positions` | every 4h (:25) | raw items matching the tracked channels, accounts or keywords | positions |
| relay | `python -m digest relay` | hourly | new posts in `RELAY_TG_CHANNELS`, forwarded verbatim (no summarization) | relay |
| backfill/ops | `scripts/*.py` | manual | — | — |

The first three form a cascade: each rung consumes the one below, so the
daily never sees raw items and the weekly never sees anything but daily
briefs.

`patreon` and `positions` are NOT part of that cascade. Each owns its items
end to end — collected, summarized and delivered into its own topic, and
structurally excluded from the window sweep so nothing is ever covered
twice. `positions` additionally stays SILENT when the window held only
chatter (see `prompts/positions.md`), which is what lets it run every 4
hours without becoming noise. Neither reaches the HTML site or email. With
`CONNECTOR_LANES` set (default off), each real post is additionally PUT to the
news-site Worker's `lane_posts` table, which only ChatGPT's MCP
`list_lane_posts` tool reads (ADR 15); Telegram delivery does not depend on it.

`relay` is not a lane at all: it forwards every new post from the configured
public channels into its topic with Telegram's native forward (media,
albums and the "Forwarded from" header intact), no model in the loop, no
`items`/`digests` rows — only a cursor per channel. First run seeds the
cursor and forwards nothing; there is never a history backfill.

Because the forward is sent by your OWN user session, Telegram gives *you* no
notification for it (it does notify everyone else in the group). So after a
batch lands, the notify bot posts one short `🔔 <channel> · N new posts` line
into the same topic — a different sender, therefore a real notification. It is
soft-failing: the posts and their cursor are already committed, so a failed
ping costs one notification, never the run.

### Run-mode arguments

```
python -m digest                       # window run, all channels
python -m digest hide:telegram         # window run, no Telegram ping
python -m digest hide:telegram,site    # window run, stored + archived only
python -m digest daily --force         # bypass the daily duplicate-fire guard
```

`hide:<channel>` (`email`, `site`, `telegram`, comma-separated) produces and
stores the digest exactly as normal — the row, its stamped items, the archive
copy and every downstream consumer are untouched — and only suppresses the
reader-facing channel. `hide:site` without `hide:telegram` is rejected at
startup: the Telegram TL;DR links to the digest's own site page, so hiding
only the site would ship a real ping pointing at a page that was never
published. It is accepted on the window path only.

Which runs use it is a scheduling decision (`infra/azure/main.tf`, mapped to
arguments in `digest/cloud_run.py`): the Azure jobs split the 6-hourly window
into three — `daytime` at 06/12 UTC plain, `overnight` at 00 UTC
`hide:telegram` (no 2am Budapest ping, but the site still carries overnight
news for morning readers), and `evening` at 18 UTC `hide:telegram,site` (the
20:30 daily brief republishes that same window 30 minutes later).

`--force` is the owner's manual escape hatch past `run_daily`'s duplicate-fire
guard, for a deliberate second daily run on the same day. It is read only
alongside `daily`.

Runs as a one-shot container (`docker compose run --rm digest` locally, an
Azure Container Apps job in production) on a schedule, not a long-running
service.

## Quickstart (local dev)

```
git config core.hooksPath .githooks   # enable the no-direct-push-to-main hook
uv sync
cp .env.example .env        # fill in the values below
uv run python scripts/telegram_login.py   # one-time Telethon login, Phase 1
uv run python -m digest
```

## Environment variables

Read exclusively in `config.py` — no other module touches `os.environ`.
Defaults in parentheses; **(secret)** means it comes from Azure Key Vault at
deploy time and must never be committed or logged.

**Core**

| Variable | Description |
|---|---|
| `TG_API_ID` / `TG_API_HASH` | Telegram API credentials from my.telegram.org. **(secret)** |
| `TG_SESSION` | Telethon user session string. **(secret)** |
| `TG_CHAT_ALLOWLIST` | Comma-separated chat/group IDs to collect from. |
| `STATE_DB_PATH` | SQLite state database (`./state.db`). |
| `ARCHIVE_DIR` | Where markdown digest copies are archived (`./archive`). |

**Collectors** — each is off unless enabled; `NEWS_FEEDS`, `PATREON_*`,
`POSITIONS_TG_CHANNELS`, `POSITIONS_X_ACCOUNTS`, `POSITIONS_KEYWORDS` and
`RELAY_TG_CHANNELS` use an empty-means-disabled shape instead of a flag.

| Variable | Description |
|---|---|
| `X_ENABLED` | Master switch for the X collector (`false`). |
| `X_COOKIES_PATH` / `X_COOKIES` | X session cookies — supply exactly one. **(secret)** With `X_COOKIES_PATH`, the rotated jar is persisted alongside it as `<path>.live` after every successful collect, and whichever of the two is newer is used — so refreshing the seed file automatically takes precedence again. |
| `NEWS_FEEDS` | Comma-separated RSS/Atom URLs. Enables the news collector iff non-empty. |
| `POLYMARKET_ENABLED` | Polymarket collector switch (`false`). |
| `POLYMARKET_API_BASE` / `POLYMARKET_PROXY_KEY` | Endpoint and its key. **(secret)** |
| `POLYMARKET_TOP_N` / `POLYMARKET_SWING_THRESHOLD` | How many markets, and the probability move that makes one notable. |
| `HACKERNEWS_ENABLED` / `HACKERNEWS_TOP_N` | Hacker News front-page collector (`false`) and how many front-page stories per run (`15`, range 1–30). No auth. |
| `CLUB_TRIGGER_URL` / `CLUB_TRIGGER_TOKEN` | [Club email trigger](#club-email-trigger). Optional HTTPS origin and secret for the marker check. |
| `CLUB_LOGIN_EMAIL` / `CLUB_LOGIN_PASSWORD` | Club-only login pair. Both are secrets. The member check uses them without changing the source. |
| `CLUB_AFTER_URL` | Initial article checkpoint. Leave unset during staging. |
| `PATREON_CAMPAIGN_ID` / `PATREON_SESSION_COOKIE` | Patreon collector, used only by the `patreon` run mode. Enabled iff **both** are set — setting exactly one is a startup error, not a half-disabled collector. The cookie is the owner's own `session_id` for a paid account. **(secret)** |
| `POSITIONS_TG_CHANNELS` | Telegram usernames (no `@`) claimed by the positions tracker instead of the window digest. |
| `POSITIONS_X_ACCOUNTS` | X screen names (`@` optional) claimed the same way. **Requires post notifications (the bell) enabled for each account in the X app** — the collector only fetches an account's posts when a notification names it. |
| `POSITIONS_KEYWORDS` | Free-text terms (min 4 chars) that claim an item from **any** source, so the project's news is pulled out of general channels and feeds too. Keep them distinctive — cashtags and proper names, never a bare `ASI`/`FET`; an over-broad term can make unrelated stories vanish from every channel. |
| `RELAY_TG_CHANNELS` | Telegram usernames (no `@`) whose new posts the `relay` run mode forwards verbatim into the hub topic via the user session. Requires a numeric `TELEGRAM_NOTIFY_CHAT_ID`. The bot token is optional but recommended: without it the forwards arrive **silently for you**, since Telegram never notifies an account about its own messages. |

**Summarization** starts with signed-in `codex exec`. The API fallback
requires confirmed subscription allowance exhaustion, a leased cloud job,
`OPENAI_API_KEY` and the specific task switch. Every switch defaults to
false. Azure Terraform blocks the key under ADR 17. Activation requires
a separate decision.

| Switch | Eligible work | Model and effort |
|---|---|---|
| `WINDOW_API_FALLBACK_ENABLED` | Daytime, evening and overnight summaries | GPT-6.3 Astra, medium |
| `DAILY_API_FALLBACK_ENABLED` | Daily draft | GPT-6.3 Astra, medium |
| `WEEKLY_API_FALLBACK_ENABLED` | Weekly draft | GPT-6.3 Astra, medium |
| `TRANSLATION_API_FALLBACK_ENABLED` | Hungarian window, daily and weekly translation | GPT-6.3 Astra, low |
| `VERIFICATION_API_FALLBACK_ENABLED` | Daily verification with hosted search | GPT-6.3 Astra, medium |
| `POSITIONS_API_FALLBACK_ENABLED` | Tracked projects, including quiet results | GPT-6.3 Astra, medium |
| `PATREON_API_FALLBACK_ENABLED` | Individual paid posts | GPT-6.3 Astra, medium |

The original prompt can include private content. Requests use `store: false`
and must match the subscription model and effort above. Verification uses
the Responses API with at most four hosted tool calls, further limited by
`VERIFY_DAILY_MAX_WEB_OPS`. Only completed page opens can add URLs.
All other API calls use text-only Chat Completions. A failed translation
leaves the English brief intact. A failed verification keeps the draft
and adds the existing warning. Context primers stay subscription-only.

**Monthly budget.** All tasks share $100 in reservations per UTC calendar
month, based on the attempt date. There is no daily limit. Text requests
reserve one input token per UTF-8 byte plus 2,048 for framing and up to
16,384 completion tokens including reasoning, rounded up to cents using
long-context cache-write and output rates. Verification reserves $22.03 to
cover additional search content and tools. Prompts above 280,000 bytes
are skipped intact. Recheck [Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) and
[tool prices](https://developers.openai.com/api/docs/pricing) before activation.

Reservations are checkpointed before sending and never refunded, including
timeouts. Replaying a slot cannot repeat a reserved step or Patreon post.
The ledger measures this deployment's reservations. It cannot see provider
credit renewals, actual charges or other workloads. An older backup can
lose reservations. Keep fallback off during recovery until reconciled.
The first eligible job with a switch and key upgrades SQLite from v9 to
v10. Disabling retains v10. After activation use a rollback image that
understands both the schema and the monthly budget.

[Azure Terraform](infra/azure/main.tf) pins Astra at medium effort and
translation at low, overriding private model settings. Azure leaves the
refusal retry off. Other deployments can set a distinct
`TRANSLATE_MODEL_FALLBACK` for one subscription retry after a refusal. `codex exec` runs a
coding agent, so every call is locked down in `digest/codex_cli.py`: read-only
sandbox, no user config or rules, no shell, and no web access except in
`verify.py`, the one call that needs it. The login is a file the CLI rewrites;
the [Azure runbook](docs/azure-migration.md#codex-login) covers how the jobs
keep it.

| Variable | Description |
|---|---|
| `CODEX_MODEL` | Model for the summaries (`gpt-6.3-astra`). Every model setting must be a `gpt-...` id; a leftover `claude-...` id is a startup error. |
| `CODEX_TIMEOUT_SECONDS` | Per summarize call (`300`; the deployment sets 600). |
| `CODEX_EFFORT` | `low`/`medium`/`high`/`xhigh`/`max` (`medium`). |
| `CODEX_HOME` | Directory that holds the Codex login, `auth.json` (the CLI's default is `~/.codex`). Azure sets it; never point it at a login another machine or job uses. |
| `TRANSLATE_HU_ENABLED` | Hungarian translation pass (`false`). |
| `TRANSLATE_MODEL` / `TRANSLATE_MODEL_FALLBACK` | Primary (`gpt-6.3-astra`) and an optional second subscription model for refusals (empty by default). |
| `TRANSLATE_EFFORT` | `low`/`medium`/`high`/`xhigh`/`max` (`low`). Independent of `CODEX_EFFORT`, which drives the summarizer. |
| `TRANSLATE_TIMEOUT_SECONDS` | Per translate leg (`300`) — **applies to each leg, so the worst case is 2×**. |
| `VERIFY_DAILY_ENABLED` | Web-verification pass over the daily brief (`false`). |
| `VERIFY_DAILY_TIMEOUT_SECONDS` / `VERIFY_DAILY_MAX_WEB_OPS` | Its budget (`600`) and its self-policed tool-call guidance (`20`). |
| `VERIFY_DAILY_MODEL` / `VERIFY_DAILY_EFFORT` | Default to `CODEX_MODEL` / `CODEX_EFFORT`. |
| `CONTEXT_ENABLED` | Story-arc context primers, generated after the daily brief ships (`false`). |
| `CONTEXT_MAX_PER_RUN` / `CONTEXT_MODEL` / `CONTEXT_TIMEOUT_SECONDS` | Primer bounds: calls per daily run (`3`), model (`gpt-6.3-astra`), timeout (`120`). |

**Delivery** — the app refuses to start with every channel disabled.

| Variable | Description |
|---|---|
| `EMAIL_ENABLED` | Email channel (`true` — the role default; **disabled on the owner's deployment**). |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` | iCloud SMTP (`smtp.mail.me.com`, `587` STARTTLS). |
| `SMTP_PASSWORD` | iCloud app-specific password. **(secret)** |
| `DIGEST_FROM` / `DIGEST_TO` / `DIGEST_FROM_NAME` | Envelope fields (`Digest`). |
| `SITE_PUBLISH_URL` / `SITE_INGEST_KEY` | News-site ingest endpoint and its key. **(secret)** |
| `CONNECTOR_LANES` | Comma list of `positions` and `patreon`: also PUT each real post to the Worker for ChatGPT's MCP connector. Empty (default) is off; non-empty requires `SITE_PUBLISH_URL`. Non-secret. |
| `SITE_PUBLIC_BASE` | Public base URL used to build reader-facing links. |
| `ARC_KEYS_SITE_ENABLED` | Send story-arc keys with the site payload (`true`). |
| `TELEGRAM_NOTIFY_BOT_TOKEN` | Bot token for the TL;DR ping. **(secret)** |
| `TELEGRAM_NOTIFY_CHAT_ID` | Target chat/group. |
| `TELEGRAM_NOTIFY_THREAD_ID` | Forum topic for window digests. |
| `TELEGRAM_DAILY_THREAD_ID` / `TELEGRAM_WEEKLY_THREAD_ID` | Separate topics for the daily and weekly briefs; unset means they land in the window topic. |
| `TELEGRAM_PATREON_THREAD_ID` / `TELEGRAM_POSITIONS_THREAD_ID` / `TELEGRAM_RELAY_THREAD_ID` | Same, for the Patreon posts, the positions tracker and the relay. `0` is a real value (post to the group root), so unset is the only "not configured" state. |

**Operations**

| Variable | Description |
|---|---|
| `STALE_BACKLOG_WARN_HOURS` | Age at which an unsummarized item makes a run log a `stale_backlog` WARNING naming its source (`24`). Report-only — it never fails a run. Detects a source that has stopped draining, which is otherwise invisible because the run still succeeds. |

## Container

```
docker compose build          # build the image locally
docker compose run --rm digest   # one-shot run (no daemon, no ports)
```

The summarizer authenticates with a ChatGPT subscription login, not an API
key. Log in once; the login lands in the named volume `digest-codex`:

```
docker compose run --rm --entrypoint codex digest login --device-auth
```

Without it the first run that collects any items fails at summarization. The
CLI refreshes the login file itself, so the volume has to persist. Use a login
of its own here: do not copy `~/.codex/auth.json` from your workstation,
because whichever copy refreshes first invalidates the other.

Local state (SQLite db, markdown archive) lands in
the named Docker volume `digest-data`, mounted into the container at
`/data`. A named volume is used instead of a `./local-data:/data` bind mount
because Docker initializes a named volume's contents (and ownership) from
the image on first run: `/data` in the image is already chowned to the
container's uid-1000 (non-root) user, so the volume is writable from the
very first `docker compose run`. A bind mount, by contrast, would have
Docker auto-create the host directory as root on first run, which shadows
that chown and leaves the uid-1000 process unable to write — silently
breaking the container. `compose.yml` here is for local dev only — production
runs as Azure Container Apps jobs (see Deployment below). Releases are git tags
(`vX.Y.Z`); a merge to `main` that
changes shipped files (`Dockerfile`, `digest/`, `prompts/`, `pyproject.toml`,
`uv.lock`) is tagged as the next calendar version (`vYYYY.M.N`: UTC year,
unpadded month, per-month counter) by `.github/workflows/auto-release.yml`; a
hand-pushed tag is still respected.
`.github/workflows/release.yml` builds and pushes the image to GHCR, baking
the release version into it (`APP_VERSION` build-arg -> `DIGEST_APP_VERSION`),
which the app stamps into each digest's `provenance.app_version`.

To inspect the archive without a shell in the running container:

```
docker compose run --rm --entrypoint ls digest -la /data/archive
```

or copy files out via a temporary container:

```
docker run --rm -v digest-data:/data -v "$PWD":/backup busybox \
  cp -r /data/archive /backup/
```

To reset all local state (start clean, e.g. after a schema change):

```
docker volume rm digest-data
```

(`compose.yml` pins the volume's literal name via `name: digest-data`, so
it is *not* project-prefixed — the commands above address the exact volume
the service uses).

## The news site (`workers/news-site/`)

One of the delivery channels lives in this repo as source: the Cloudflare
Worker that receives each finished digest over `PUT /ingest/:id` and serves
the private archive readers actually browse. It moved here from the
`Dezoxy/toom-edge` infra repo (with its full history) because it is a
component of this service, not of that estate — what stays there is the
Terraform that binds the two hostnames (`news_site.tf`).

It is a separate program with a separate toolchain and a separate deploy:

| | This service | The Worker |
|---|---|---|
| Language | Python 3.12 (uv) | JavaScript (no build step) |
| Tests | `uv run pytest` | `cd workers/news-site && npm ci && npm test` |
| Ships via | git tag -> GHCR image -> image pin in `infra/azure/` -> Azure jobs | `wrangler deploy` from `workers/news-site` |

The two are coupled only by the ingest contract (`INGEST_KEY`, the payload
shape validated in `workers/news-site/src/ingest.js`) and by the `#sN`
section-anchor numbering both sides derive independently — see that repo
directory's `README.md`, which is the authoritative document for the site.

## Deployment

Production has run on Azure since 2026-10-08, as nine scheduled Container Apps
Jobs in West Europe. Before that it ran on the homelab `01-myapps-vm` (systemd
timers, deployed by the separate `~/Developer/toom-platform-homelab`
repository); that VM no longer runs the digest. A git tag (pushed by hand, or
created by `auto-release.yml` after a merge touching shipped files) builds and
publishes the paired Club image first and then the standard image to GHCR
through `.github/workflows/release.yml`.

The Azure stack lives here in `infra/azure/`: nine Container Apps Jobs, leased
Blob-backed SQLite bundles and explicit reviewed OIDC plan/apply. Terraform state
uses a separate Azure Blob backend; digest credentials use an app-owned Key
Vault. A merged bump of the tracked image pin
(`infra/azure/image.auto.tfvars.json`) deploys that image automatically, but only
when a guard confirms the plan changes nothing except the image of all nine jobs;
every other infrastructure change, including any schedule, goes through the
manual plan/apply. See [the Azure migration runbook](docs/azure-migration.md)
for subscription authentication, the state handoff and activation history,
cloud recovery and homelab retirement. Recovery stays within Azure; there is no
procedure for returning execution to the VM.
The Codex CLI and the official Node image are pinned in the `Dockerfile` (Node
by tag and digest) and bumped by Renovate. Model calls run on the ChatGPT
subscription login the jobs keep in Key Vault; there is no API key and no
fallback provider.

The Worker deploys on its own track and is not part of that chain: a tag
here ships the Python service only. Deploying the site is `wrangler deploy`
from `workers/news-site` (see its README) — cutting a release tag does not
touch it, and vice versa.

## Runbook: refreshing the X session cookies

The X collector authenticates with a browser session cookie jar, never a
login (`build_client` deliberately never performs anything login-shaped —
see its docstring). Sessions die eventually, and when one does the collector
fails with `x auth/cookie error: Unauthorized` (HTTP 401) and X contributes zero items
until the jar is replaced. Since 0.26.3 the rotated jar is persisted after
every clean collect, so this should be rare — but it is still the recovery
procedure when it happens.

**Symptom:** `x auth/cookie error: Unauthorized` in the run logs, `"x": "failed"`
in `run_summary`, and `failed_sources: ["x"]` on the digest. Since 2026-11-17 it is
usually preceded by `x transaction-id handshake unavailable (InvalidSession)`: a dead
cookie is served X's logged-out page, which the handshake cannot sign from. Since
twifork 2.4.1 a live cookie completes the handshake, so that warning on its own (with
`"x": "ok"`) means the handshake itself broke -- an X layout change, or a failed
abs.twimg.com fetch; the type name in parentheses says which -- not a dead cookie, and
needs no rotation.

### 1. Use a dedicated browser session

Logging out of the browser session these cookies came from invalidates them.
Export from a **separate Chrome profile** (or an Incognito window), then close
the window *without* logging out — that session then lives independently of
everyday browsing. Avoid X → Settings → Security → "Log out of all other
sessions" afterwards, which revokes it.

### 2. Read the cookies from DevTools

`auth_token` is **HttpOnly**, so `document.cookie` in the Console returns only
`ct0` — a jar built that way looks plausible and fails with `Unauthorized`.
Use the Application panel, which reads the cookie store below that boundary:

1. On `https://x.com`, logged in → `F12` → **Application**
2. **Storage → Cookies → `https://x.com`**
3. Copy the **Value** of `auth_token` and `ct0`, in one sitting — `ct0` is the
   CSRF token paired to that session.

### 3. Store the jar (shared preparation)

Exactly two keys, which is what `load_cookies` expects:

```json
{"auth_token":"...","ct0":"..."}
```

Create a private directory first (mode 0700), set `DEST` below to its path, and
use an existing-file permission check so a prior file cannot stay world-readable.
Capture the two values without either the shell or your history seeing
them — the prompts are hidden, and the readout at the end is how you
confirm the paste landed. (Pasting raw JSON at a zsh prompt is a trap:
`{...}` is brace expansion, so it is mangled into a "command not found"
that embeds the credential in your history.)

```bash
python3 - <<'PY'
import getpass, json, os, sys

DEST = "/PRIVATE/DIGEST_ROTATION/x-cookies.json"
at  = getpass.getpass("paste auth_token, then Enter: ").strip()
ct0 = getpass.getpass("paste ct0,        then Enter: ").strip()

errs = []
if not at:  errs.append("auth_token is empty")
if not ct0: errs.append("ct0 is empty")
if at  and any(c.isspace() for c in at):  errs.append("auth_token contains whitespace")
if ct0 and any(c.isspace() for c in ct0): errs.append("ct0 contains whitespace")
if at and at == ct0: errs.append("same value pasted twice")
if at.startswith('{') or ct0.startswith('{'):
    errs.append("paste the bare VALUES, one per prompt - not the whole JSON")
if errs:
    print("\nNOT written:", file=sys.stderr)
    for e in errs: print("  -", e, file=sys.stderr)
    sys.exit(1)

fd = os.open(DEST, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
os.fchmod(fd, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump({"auth_token": at, "ct0": ct0}, f)
print(f"\nwrote {DEST} (0600)")
print("validated two non-empty, distinct cookie values")
PY
```

### 4. Select the active runtime

**Current (Azure):** use the guarded [cloud X-cookie rotation
procedure](docs/azure-migration.md#rotate-the-cloud-x-cookie-jar). Pass the private
JSON to `uv run python -m digest.cloud_cookies /PRIVATE/cookies.json
--operator-login` with the configured Azure runtime namespace and scoped Blob
access. This updates canonical seed/live state under the lease; no X-cookie
secret exists in the dedicated vault. Verify a Manual X-enabled run before
resuming schedules. A homelab vault update does not reach cloud jobs.

**Retired VM path:** the digest no longer runs on the VM, so the upload and
deploy steps below no longer reach production. They are kept as the record of
how the VM was rotated.

**`--tags` is mandatory, not decoration.** `az keyvault secret set` creates a
new secret VERSION, and versions do not inherit tags. The deploy discovers
secrets with `[?tags.folder=='digest'].{id:name, envvar:tags.envvar}`
(`.github/actions/azure-secrets` in the homelab repo), so a rotation that
drops those tags makes the secret invisible to the fetch: `DIGEST_X_COOKIES`
is never exported, the Ansible task's `when` guard fails, and
`Write notification-digest X cookies file` reports **`skipping`** while the
deploy still goes green. That is exactly what happened on 2026-09-06 —
`file-encoding` survived only because `--file` re-adds it automatically.

```bash
az keyvault secret set \
  --vault-name kv-homelab-prod-th \
  --name digest-x-cookies \
  --file /PRIVATE/DIGEST_ROTATION/x-cookies.json \
  --tags envvar=DIGEST_X_COOKIES folder=digest file-encoding=utf-8 \
  --output none && echo uploaded

rm -f /PRIVATE/DIGEST_ROTATION/x-cookies.json
```

`--output none` because the default prints the secret value back at you.

Verify BOTH the shape and the tags — the tags are what the deploy needs, and
a jar with the right keys but no tags will silently not deploy:

```bash
az keyvault secret show --vault-name kv-homelab-prod-th --name digest-x-cookies \
  --query "tags" -o json

az keyvault secret show --vault-name kv-homelab-prod-th --name digest-x-cookies \
  --query value -o tsv | python3 -c "import json,sys; print('keys:', sorted(json.load(sys.stdin)))"
```

Want `envvar`/`folder`/`file-encoding` present, and
`keys: ['auth_token', 'ct0']`. If the tags were already lost, restore them
without touching the value:

```bash
az keyvault secret set-attributes --vault-name kv-homelab-prod-th \
  --name digest-x-cookies \
  --tags envvar=DIGEST_X_COOKIES folder=digest file-encoding=utf-8
```

### 5. Deploy (retired VM path)

Deploy `01-myapps-vm` (Configuration only) from the homelab repo. Ansible
rewrites the seed file, whose mtime then jumps ahead of the stale
`x-cookies.json.live`, so `resolve_cookie_path` picks the fresh seed
automatically — no need to delete the old live jar by hand. From the first
clean collect onward the app persists rotations again.

Check the deploy summary artifact before trusting it: the task
`Write notification-digest X cookies file` must report **`changed`**. If it
says `skipping`, the tags are missing (see above) — the deploy will still be
green, and the old jar will still be in place.

Then confirm with the next digest's `source_counts`, which should carry an
`x` key.

### The other session credentials

`PATREON_SESSION_COOKIE` and `TG_SESSION` are also
long-lived session credentials. Until the 2026-10-08 cutover they were rotated
by updating the homelab vault and deploying the VM; now use the
[dedicated-vault credential rotation
procedure](docs/azure-migration.md#credential-rotation-after-cutover): update the
active digest vault, verify a Manual Azure run, then resume jobs. Homelab
deploy is no longer the rotation path. These credentials have none of the X
mechanics above: they are env vars rather than files, sent as hand-built
headers over stateless `urllib` (or, for Telegram, an MTProto auth key), so
nothing rotates and there is no live jar. Each already reports its own auth
death explicitly — see
`patreon.py`'s `current_user_can_view` check (Patreon degrades to
HTTP 200 with empty bodies rather than erroring), and `telegram.py`'s
prefetch abort.

## Status

In production on Azure Container Apps jobs since 2026-10-08; the owner's homelab
VM ran it before that. Nine jobs, each on its own schedule: three window jobs
(`daytime`, `overnight` and `evening`, the latter two `hide:`-suppressed),
`daily`, `weekly`, `patreon`, `positions`, `relay` and a `backup` job. The live
delivery channels are the Telegram TL;DR ping and the news site, with email
implemented but disabled there. Hungarian translation, the daily verification
pass and story-arc context primers are all enabled on that deployment, though
each defaults off here.
See PLAN.md for the phased plan and per-phase progress.
`docs/pr-summaries/` holds historical per-PR summaries that a since-removed CI
workflow generated — don't hand-edit them. New ones are produced on demand with
`/pr-summary <n>`.

## Club email trigger

The KriptoVadász integration needs no always-on computer. By default the
hourly Azure job continues to collect Patreon posts. The
optional [Cloudflare receiver](workers/club-inbound/README.md) records
a counter for verified notifications. The email may contain just a preview.
The Worker ignores the email body and never follows links.

### Checks before switching sources

Build the optional image and verify Firefox against synthetic pages with
networking disabled. No browser profile, personal login or live content is used.

```sh
docker build --target club -t digest-club:check .
docker run --rm --network none --cpus 0.5 --memory 1g --entrypoint python \
  digest-club:check -m digest.club_check --smoke
```

With the marker origin and token injected securely, run
`python -m digest.club_check --pending`. This prints the pending generation
or `none`. It never acknowledges a notification, starts a browser, restores
the digest database or sends a message. The [Azure runbook](docs/azure-migration.md#club-preflight)
covers a one-execution override. The standard image stays browser-free.

With the login pair injected, `python -m digest.club_check --member` makes
one normal sign-in attempt in a new browser and reads the latest article.
It prints counts only. There is no persisted profile. A challenge or failed
sign-in stops the check. Never switch sources on a failed check.

### Cutover

Before enabling collection, confirm permission for automation and external processing under
the [Club terms, sections 11, 13 and 14](https://kriptovadasz.hu/#aszf)
and [Circle terms](https://circle.so/terms). A full run stores article text
in SQLite and submits it for summarization. Delivery remains in the existing
private Telegram topic and authenticated connector.

Setting `CLUB_AFTER_URL` with the login pair and both trigger settings enables
the Azure gate. The initial URL must identify the last overlapping article
already delivered. Both Patreon credentials must be absent in that job.
The first page is read newest first, stopping at the saved Club cursor or
initial URL. A missing checkpoint, login redirect or empty article fails the
run. Reconcile manually if the checkpoint falls off the page. Text is capped
at 48,000 characters, including the title. The button opens the original
article. There is no separate Club video link.

The job checks for pending mail hourly at minute 50 UTC. On a quiet hour
it skips browser startup, the state lease and model login. The 06:50 UTC
run checks the feed even if the notification service is down. After successful
processing and a durable checkpoint, Azure acknowledges just the generation
it observed. Later arrivals stay pending. A quiet first read stays pending
until a later successful daily check in case the email arrived early.
Non-article notifications can therefore cause extra browser runs. Budget for
hourly container starts, image pulls and these retries when comparing costs.
