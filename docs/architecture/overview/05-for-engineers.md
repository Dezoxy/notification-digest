## For engineers

A reading path for someone who would build or review this system's design:
what bounds it, what it is built from, what a run actually guarantees, which
trade-offs were made on purpose, what you do not control, and what a change
must satisfy before it merges. Six stops.

### What the system is and what bounds it

Almost every structural choice here follows from two facts: there is exactly
one owner, who is also the only operator and the only reader (C-01), and
Telegram and X are reached with the owner's own personal account sessions,
not service or bot credentials (C-02). Collection is always outbound —
nothing the system runs accepts an inbound connection from a source.

![Context view: who reads the digest, what writes it, and where it comes out](embed:Context)

Eight constraints (C-01 through C-08) fix the option space; six assumptions
(A-01 through A-06) are believed, not proven, each naming what breaks if it
is wrong — A-03 (the site database is rebuildable) and A-04 (Azure access
control holds) carry the most structural weight. See **Constraints**
and **Assumptions**, later in this document.

### The building blocks and the trust split

Four containers do the work: the Digest Runner collects, summarizes and
delivers; the State Database is the system of record; the News Site serves a
public archive; the Site Database is a disposable rendering copy. The runner
is not a service — an Azure Container Apps job starts it on a schedule, it
does one job, and exits, so every outbound call it makes lives inside a run
with a beginning and an end. That is also the trust split: the runner and its
state sit inside the owner's Azure subscription holding personal-account
secrets, while the site is a public-facing Cloudflare Worker that only ever
receives already-summarized content.

![Containers view: the building blocks and the trust boundary between them](embed:Containers)

### What one run does, and why a re-run is safe

![Runtime view: what happens during one scheduled digest run](embed:DigestRun)

A run first takes a lease on the state in Blob Storage and restores the
SQLite state to local disk; it then reads the last-seen cursor per source
before fetching anything, and advances it only after the new items are
committed, checkpointing the state back as it goes. The lease, not the
cursor, is what keeps two runs from overlapping and from sharing the one
Telegram session (ADR 7). That ordering is what
makes a crashed or re-run process harmless: it collects nothing already
recorded and delivers nothing already sent. This is QA-01, idempotency — the
one property this design will not trade away, built from three independent
mechanisms: storage-level uniqueness (`items.UNIQUE(source, source_id)`),
cursor advancement only after commit, and an idempotent delivery upsert
(`PUT /ingest/:id`, plus `push_sent`'s claim-once insert). See **Data
Architecture**, later in this document, for the exact mechanisms.

### The decisions already made

Eighteen ADRs, each naming its trade-off:

- **ADR 1** pins the X client exactly, trading automation for an audited bump.
- **ADR 2** falls back across models on refusal, trading a cost cap for uptime.
  Its OpenRouter provider was replaced by the Claude API in ADR 9, and the
  whole fallback chain by ADR 17, which has no fallback.
- **ADR 3** keeps SQLite authoritative; D1 is a disposable copy, unrehearsed.
- **ADR 4** keeps email live but off, trading upkeep for a zero-config start.
- **ADR 5** relays one lane verbatim, trading C-04's rule for uncaptioned media.
- **ADR 6** releases by tag, deploys by pin bump, trading speed for an
  auditable history. Since ADR 7 the pin lives in this repository.
- **ADR 7** moved the runner to Azure Container Apps jobs, with SQLite restored
  from and checkpointed to Blob Storage under a lease. The move traded the
  VM's local disk and lock for provider coupling.
- **ADR 8** gives the digest its own state storage and Key Vault rather than
  sharing the homelab's.
- **ADR 9** fell back to the Claude API without any API key, by exchanging
  the job's managed-identity token through Microsoft Entra ID and workload
  identity federation. Superseded by ADR 17.
- **ADR 10** routes Polymarket, which ISPs in Hungary block, through the
  owner's own Cloudflare Worker. Its Reddit part failed on 2026-10-22, when
  Reddit stopped serving logged-in sessions through it, and is superseded by
  ADR 12.
- **ADR 11** moved Reddit to a proxy on the owner's Mac mini homelab behind
  Cloudflare Access, on the premise that a residential IP would fix it. That
  premise was disproved on 2026-10-23 (an amendment records the evidence): Reddit
  refuses logged-in sessions from Linux clients by their network fingerprint.
  Superseded by ADR 12.
- **ADR 12** retires Reddit as a source (2026-10-23): imitating a browser is
  evasion, anonymous RSS ends on 2026-11-13, a third-party scraping API is
  opaque, and the owner's coverage comes from other sources. The collector, its
  configuration, both proxies and their credentials are removed.
- **ADR 13** lets ChatGPT read the daily editions through a read-only MCP
  endpoint on the news site (2026-11-22). ChatGPT's browsing tool refuses the
  site's hostnames before sending a request, so a custom connector is the only
  path; its own token in the URL path gives it access to nothing else.
- **ADR 14** lets a checkpoint upload only the changed 1 MiB chunks of the state
  instead of a full bundle (2026-11-26), trading more blob operations and an
  image-rollback limit for far less upload volume. The daily recovery copy keeps
  its format.
- **ADR 15** lets the same connector also read the `positions` and `patreon`
  lanes (2026-12-02) through a separate D1 table and a fifth read-only tool,
  trading one more place the private tracker rests for not having to filter
  the site's queries. Opt-in through `CONNECTOR_LANES`, off by default in the
  code and enabled in production since 2026-12-02.
- **ADR 16** lets the connector also read the 6-hourly window digests
  (2026-12-04) through three more read-only tools, eight in all. The rows are
  already in D1 and on the HTML site, so there is no schema, runner or secret
  change; the cost is that a leaked token reads every window. Deployed
  2026-12-04.
- **ADR 17** (2026-12-03) moves every model call to `codex exec` on the owner's
  ChatGPT subscription, with the login kept in Key Vault and written back under
  the state lease. It supersedes ADR 9 and replaces the primary call of ADR 2.
  There is no fallback provider, trading resilience to a usage limit or an
  expired login for no stored API key and no metered path. Applied by hand on
  2026-12-04; that day's `daytime` and `evening` digests were summarized by
  Codex. A stored login refresh is not yet observed.
- **ADR 18** (2026-12-04) grows the connector to thirteen read-only tools: the
  weekly briefs, `get_briefing` (one call for what is new, with a `since_id`
  cursor) and full-text search over the existing index. It keeps every existing
  tool name, because a rename breaks saved ChatGPT prompts, and keeps the token
  in the URL path. It removes the unused JSON API and its `API_TOKEN`, so the
  Worker holds three secrets. The cost is a longer tool list and a leaked token
  that now also searches the archive. Not merged or deployed.

### The contracts you do not control

![Sources view: which accounts and feeds a run collects from](embed:Sources)

Every collection source and model provider is a contract with a system this
repository does not own; several are unofficial or ToS-violating access the
owner has accepted the risk of (C-03). Telegram's MTProto contract is stable
as a protocol; X and Patreon are low-stability and can break without notice —
upstream `twikit`, the base of the `twifork` client this system depends on,
already broke completely once against an X webpack change. That is why `twifork`
is pinned to an **exact version**, not the `>=` range every other dependency
uses, and every bump is gated behind Renovate's Dependency Dashboard with a
mandatory hand audit before it can be trusted (ADR 1). Polymarket is reached
through the owner's own Cloudflare Worker, not directly (ADR 10). Reddit was
retired (ADR 12). See **Integration Architecture**, later in this document, for
every source, provider and delivery contract in one table.

### What is already known to be wrong, and what a change must satisfy

Six principles (P-01 through P-06) are read from the codebase's own
conventions, not aspiration, and six items of technical debt (TD-001
through TD-006) are tracked, each with a plan or an explicit non-plan.
**TD-006 matters most before you touch delivery or backup code**: a restore
from backup can re-deliver an already-delivered digest, directly
contradicting QA-01, the one absolute guarantee this system makes — a
restored snapshot's stale delivery flags make an already-sent digest look
pending again to the retry pass, and nothing reconciles the two. See
**Architecture Principles** and **Technical Debt**, later in this document.

![Delivery view: how a change reaches production, and with which identity](embed:Delivery)

Before a change merges: `/docs-sync` audits the branch diff for
documentation it falsifies; `make check` inspects the Structurizr model
whenever `docs/architecture/` changes; `uv run ruff check .` and `uv run
pytest` cover the Python service, whose tests must never call real Telegram
or X APIs or send real email; and the news-site golden-diff contract under
`workers/news-site/` demands a zero diff for any change that should not
alter rendered output. A merge to `main` that touches shipped files is tagged
and built by CI; the image then reaches production through a Renovate bump of
the pin in this repository, applied only if the release guard finds nothing but
the image changed (ADR 6, ADR 7).
