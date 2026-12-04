## For the CTO

A reading path for whoever is accountable for what could hurt this system and
what it costs: an owner deciding whether to trust it with another account, or
a reviewer judging the honest risk picture. Five stops.

### What is reachable from outside, and what stays private

Exactly one container takes inbound traffic from the public internet: the News
Site, a Cloudflare Worker with no login and no Cloudflare Access in front of
it — a reader authenticates by possessing the capability URL
(`/t/<SITE_TOKEN>/…`), not by an identity check. Everything else, including
the Digest Runner and the State Database, runs inside the owner's Azure
subscription and is never reachable from the internet (A-04) — the Runner
never listens on a port; it starts on a schedule and only ever connects out.
Its state sits in private Blob Storage with shared-key access disabled, so
only a managed identity can read it. Secrets come from a dedicated digest Key
Vault, resolved through that identity. A deploy authenticates to Microsoft
Entra ID from GitHub Actions with a short-lived OIDC token; no cloud
credential is stored in the repository.

![Security view: what is internet-facing, where secrets and identity come from, and what stays private](embed:Security)

Detail lives in **Security Architecture** and **Trust Boundaries**, later in
this document
([source](https://github.com/Dezoxy/notification-digest/blob/main/docs/architecture/security/security-architecture.md)).

### What the credentials actually are, and why that is the sharpest risk

![Sources view: the accounts and feeds one run collects from](embed:Sources)

Every collection credential authenticates as the **owner's own personal
account** — Telegram's `TG_SESSION`, and cookie sessions for X and Patreon
(C-02). Losing one of these secrets is an **account takeover**, not a
service-credential rotation: there is no key to reissue, only whatever the
account itself can do — reading the owner's DMs, or, for Patreon, spending
against a paid subscription (RISK-002). The Telegram session is a secret in
the digest Key Vault; the X cookies live in the runtime state in Blob Storage.
None carries MFA, a property of the accounts being used unofficially. X and
Patreon sit on this same unofficial, ToS-risk access with no sanctioned
fallback if the platform revokes it (RISK-003, RISK-007), and Patreon's is a
paid subscription, so an adverse action there costs money, not just access.
Reddit was retired on 2026-10-23, which removes the one source whose access
kept breaking and its personal credential with it. Its Data Team refused the
owner's official API application; from 2026-10-21 it refused logged-in sessions
arriving from Linux clients, whatever the network; and it ends its RSS feeds on
2026-11-13 with no replacement for feed readers. The owner chose not to imitate
a browser to get around that, and the coverage of those subreddits already comes
from news RSS, Hacker News and X, so nothing replaces it
([ADR 12](https://github.com/Dezoxy/notification-digest/blob/main/docs/architecture/decisions/0012-retire-reddit-collection.md)).
RISK-007 is **not** marked accepted — the risk register calls it an open gap,
because AGENTS.md's hard rules name only the X collector explicitly, not
Patreon.

### Whose data this is, and where it goes

Collected item text — Telegram messages, X notifications and Patreon
posts — is written by people other than the owner (C-04). It is classified as
confidential third-party personal data, retained for 90 days after its digest
delivers (14 if never summarized), and never republished verbatim: the public
News Site gets a model-written summary plus a deep link back to the original
— except the `relay` lane, which forwards whole posts verbatim into a
Telegram topic by explicit owner configuration and never touches the site.
The `positions` and `patreon` lane summaries also stay off the site; they
additionally reach ChatGPT through the MCP connector (ADR 15), which
`CONNECTOR_LANES` has enabled in production since 2026-12-02. ADR 16 added the
6-hour window digests to what the connector reads (deployed 2026-12-04). ADR 18
adds the weekly briefs and full-text search over every digest, and removes the
unused JSON API and its secret (decided 2026-12-04, not yet deployed).

**Data Classification**'s GDPR section is explicitly reasoning, not a legal
opinion: it argues that summarizing one's own feeds for personal reading is
"purely personal" processing outside GDPR's scope, then names where that
strains — the site publishes beyond the owner alone, and `relay` republishes
verbatim rather than summarizing. Nothing here can honor a deletion request
against content already collected or published. See **Data Classification**
and **Data Ownership**, later in this document.

### Recovery, and what is not guaranteed

No scenario in **Disaster Recovery** has a measured RTO — every duration
there is a rough, unrehearsed estimate, not a target. RPO is bounded by the
daily 04:15 UTC recovery bundle: up to ~24h of `state.db` writes are simply
gone if the runtime state is lost between bundles. The bundle is written to a
separate storage account, in a separate resource group, by a separate identity
— but in the same region, so it protects against a bad write to the runtime
state, not against losing the region. Restoring is a manual operator procedure
(the Azure migration runbook in the repository), no restore from that account
has been exercised yet, and it has a sharper problem than slow recovery:
because delivery flags travel with the state, restoring to a point before a
digest was marked delivered lets the normal retry pass resend it (TD-006) — a
direct contradiction of QA-01, the one absolute guarantee this system makes.
There is no automated safeguard against this today. See **Backup Strategy** and
**Disaster Recovery**, later in this document.

### Risks accepted rather than mitigated, and cost exposure

This system runs no WAF, no intrusion detection, no SIEM, and no automated key
rotation (C-01); a compromised session surfaces only as a collector auth
failure in a run's own logs, or not at all if the attacker is quiet.
Explicitly **accepted**: the single Azure region as the entire failure
domain (RISK-008, which superseded RISK-001, the single Proxmox node);
personal-account credential compromise, for which no service-credential model
exists (RISK-002); X account suspension or any
source losing free access, with no budget line to replace one (RISK-003,
RISK-006); the summarization cost exposure (RISK-004) — no metered path exists any
more (every call runs on the flat-fee ChatGPT subscription, ADR 17), so the
exposure is the subscription's usage limit, not spend, and QA-07 still states
that no cap is enforced in code; and the lack of a fallback provider
(RISK-016). Cloud spend is the same shape: a
monthly budget alert on the resource group notifies the owner and stops
nothing (RISK-013). Hosting on Azure also adds three things that are designed
but not yet proven in practice: a restore from the backup account (RISK-010),
a refreshed Codex login stored back to the real vault and a real refusal or
usage limit from the CLI (RISK-017, RISK-018; digests have been summarized by
Codex on the Azure jobs since 2026-12-04), and two overlapping executions
contending for the one state lease that keeps them apart (RISK-009). Not
marked accepted: RISK-005 (a model refusal, which now fails the window) and
RISK-007, above. See
**Architecture Risks** and **Quality Attributes**, later in this document.
