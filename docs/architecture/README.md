# Architecture

The architecture of notification-digest: a single-owner service that collects
the owner's own notifications on a schedule, summarizes each window with a
language model, and delivers a digest with deep links.

Start with [the architecture overview](overview/01-notification-digest.md). It is
also the Documentation tab of the Structurizr workspace and the opening pages of
the exported PDF.

## Reading paths

The architecture description lives in [`overview/`](overview/). Structurizr
imports that folder as its Documentation tab and the PDF is built from it, so
the two render the same document — and the PDF is complete on its own: no
section needs a link followed to be understood.

It opens with routes for different readers:

| Section | For |
|---|---|
| [Notification Digest](overview/01-notification-digest.md) | What the system is, its context, building blocks and one run |
| [Scope](overview/02-scope.md) | What is covered, what is not, what was deliberately not built |
| [For stakeholders](overview/03-for-stakeholders.md) | What it produces, what it costs, what could go wrong. No protocols |
| [For the CTO](overview/04-for-the-cto.md) | Exposure, data, recovery, accepted risk, cost |
| [For engineers](overview/05-for-engineers.md) | The design, the runtime, the decisions, the merge gate |
| [For operators](overview/06-for-operators.md) | How a change ships, what fails together, backup and recovery |
| [Glossary](overview/07-glossary.md) | Terms used with a specific meaning here |

Every register below then follows **in the same document**. Each is authored
once, in its own folder where its IDs are owned, and symlinked into `overview/`
as `NN-name.md` so it appears in the tab and the PDF in a fixed order. That is
what `check_overview_complete` enforces: a register nobody symlinked is
invisible in the artifact people are handed, while still looking present here.

`pdf-sections.txt` stays empty. It exists only to append pages the tab does not
have, and nothing should.


## View register

Every view answers one question for one audience. Budgets come from the
`architecture-views` skill: 7 elements/8 arrows for an audience overview, 10/12
for a technical structural view, 7 participants/8 interactions for a runtime
scenario, 12 boxes/8 arrows for deployment. A view is split at its budget rather
than enlarged. Omissions are registered so a focused view is not mistaken for
the whole system.

| Key | Audience | Question | Selection | Omits (and where that lives) | Update trigger | Visual check |
|---|---|---|---|---|---|---|
| Landscape | Everyone | Which systems does the digest sit between? | Everything except delivery tooling: 12 elements, 13 arrows (counted by addition, not from a render), including Egress Proxies between the runner and Polymarket and ChatGPT, which reads the site | Delivery tooling, which is the `Delivery` view's question | A source, channel or egress proxy is added or removed | Changed by ADR 17 (Claude became Codex, Entra removed; merged after the 2026-12-04 check) and not looked at since. Last verified at reading size 2026-12-04 after the window digests were added (ADR 16); same minor flaw as 2026-10-23: the fan-out lines to Telegram and X pass behind the X arrow label |
| Context | Everyone | Who reads the digest, what writes it, and where does it come out? | Owner, the system, Codex, Telegram, SMTP, ChatGPT (6 elements, against the 7 budget) | The five non-Telegram sources — they are `Sources`; including all six blew the overview budget | Delivery channels, a reader or the model provider change | Changed by ADR 17 (the summarizer box is now Codex; merged after the 2026-12-04 check) and not looked at since. Last verified at reading size 2026-12-04 after the window digests were added (ADR 16) |
| Sources | Engineers | Which accounts and feeds does a run collect from? | The system, all six collection sources and Egress Proxies, which stands between the runner and Polymarket (8 elements, 7 arrows, against the 10/12 technical budget) | Delivery and state, which `Context` and `Containers` cover | A collector or egress proxy is added or retired | Verified at reading size 2026-10-23 after Reddit's removal (ADR 12) |
| Containers | Engineers, architects | What are the building blocks, and which side of the trust boundary is each on? | All four containers, both trust-boundary groups, Telegram and ChatGPT | Non-Telegram sources, Egress Proxies (a collection-path element, like the sources it fronts) and SMTP (disabled in production); the model provider, which `Context` and `DigestRun` cover; delivery tooling | A container or interface changes | Verified at reading size 2026-12-04 after the window digests were added (ADR 16) |
| Security | Owner, reviewer | What is reachable from the internet, where do secrets and identity come from, and what stays private? | The four containers plus Key Vault, the deploy path and ChatGPT (8 elements, against the 10 technical budget). The runner has two arrows to Key Vault: its secrets, and the Codex login (ADR 17) | Collection sources; their credentials are covered in [trust boundaries](security/trust-boundaries.md) | Exposure, secret flow, identity or network policy changes | Changed by ADR 17 (Entra removed, second Key Vault arrow; merged after the 2026-12-04 check) and not looked at since. Last verified at reading size 2026-12-04 after the window digests were added (ADR 16) |
| DigestRun | Engineers | What happens during one scheduled digest run? | Runner, state, Telegram, the summarizer, the site | The login restore and store around the model call, and the non-digest lanes; see [ADR 17](decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md). There is no fallback path any more | Run ordering, failure handling or delivery changes | Changed 2026-12-03 (ADR 17: the summarizer box is now Codex) and not looked at since. Reviewed 2026-10-09: known defect, see below |
| Delivery | Operators | How does a code change reach the running jobs? | Owner, Actions, registry, Renovate, Key Vault, the runner | Everything that happens during a run — none of this does | The release or deploy procedure changes | Changed 2026-12-03 (ADR 17: the runner gained a second arrow to Key Vault) and not looked at since. Last verified 2026-10-09 |
| ProductionDeployment | Operators, reviewer | Where does the digest run, and what fails together? | The Azure region, its jobs environment, both storage accounts, and the Cloudflare edge | Key Vault, Log Analytics and alerting; see [deployment architecture](deployment/deployment-architecture.md) | Hosting, placement or failure domains change | Verified 2026-10-09, minor flaw, see below |

**Visual verification status:** verification is version-specific, so it names
the version. Against **structurizr/structurizr:2026.09.19**, the pin in the
Makefile and the version the homelab Structurizr server runs, the model parses
and inspects clean (`make check`: 0 errors, 0 warnings).

The model moved from the homelab VM to Azure, and from OpenRouter to the Claude
API, on 2026-10-09. Seven views changed and were each rendered from the local
viewer (`make view`) and read at full size the same day. `Sources` did not
change. What that review found:

- **Landscape**, **Context**, **Containers**, **Security** and **Delivery**
  read cleanly. `Context` dropped to five elements once the second provider box
  went. `Delivery` has one arrow crossing (Actions to the runner over Renovate
  to the registry), which stays traceable.
- **ProductionDeployment** was switched from left-to-right to top-to-bottom. In
  the left-to-right layout the Cloudflare frame overlapped a corner of the
  Azure frame and hid its own label, which blurred the one question the view
  answers. One flaw remains: the backup arrow leaves the runner through the
  words "Container Apps environment". Wider spacing did not remove it and
  shrank the text, so the compact layout was kept.
- **DigestRun** has a defect that predates this change and that the earlier
  review missed: the two arrows to Telegram (steps 2 and 6) run through the
  Claude box, because automatic layout places both systems in one rank.
  Neither layout direction fixes it, and coordinates are not placed by hand
  here. The step numbers and labels stay readable; the box overlap is the
  known limitation. Splitting collection and delivery into two scenarios would
  remove it and is the option if this view is shown to an audience.

Two earlier fixes still hold. `Containers` does not carry the model provider:
its long arrows dominated the layout, and that question belongs to `Context`
and `DigestRun`. `DigestRun` gives steps 2 and 6 their own technology, because
two relationships exist between the runner and Telegram (collection over
MTProto, delivery over the Bot API) and without it the view drew the
collection one twice.

**Sources** and **Landscape** were reviewed at reading size on 2026-10-22,
after both gained Egress Proxies (ADR 10), when Reddit was still drawn. Reddit was
removed from the model on 2026-10-23 (ADR 12); both views lost one element and
the proxy's relay arrow to it, and both were re-rendered and checked that day;
`Landscape` was checked again on 2026-11-22 after ChatGPT was added (ADR 13).
The one flaw recorded on 2026-10-22 survives both changes: the fan-out lines
to Telegram and X pass behind the X arrow label, exactly as in the 2026-10-09
render. A valid DSL is still not a presentation-ready diagram.

`Landscape` sits at 13 elements against the 7/8 audience-overview budget. It is
kept there deliberately: a landscape's job is breadth, the fan was legible when
last rendered (one label overlap, see above), and the focused questions are
answered by `Context` and `Sources`. That is the rendered evidence the budget
rule asks for before exceeding it, recorded at 12 elements, re-stated at 13 from
the 2026-10-22 render, back at 12 after Reddit's removal (re-rendered and
checked 2026-10-23), and at 13 with ChatGPT (re-rendered and checked
2026-11-22: ChatGPT sits on the owner's side of the system and crosses no
collector line).

On 2026-12-02 (ADR 15) the descriptions of ChatGPT, of its arrow to the News
Site, of the News Site and of the Site Database changed to say that the
connector also serves the `positions` and `patreon` lanes. No element or
relationship was added or moved. `Context`, `Landscape`, `Containers`,
`Security`, `ProductionDeployment` and `DigestRun` draw those strings; all six
were exported on 2026-12-03 and looked at as downscaled PNGs: every changed
label and description fits its box and overlaps nothing. That is not a check at
reading size, so no register row is upgraded.

On 2026-12-04 (ADR 16) the descriptions of ChatGPT, of its arrow to the News
Site and of the News Site changed again, to name the 6-hour window digests. No
element or relationship was added or moved. All six views that draw those
strings were exported the same day and looked at: `Context`,
`ProductionDeployment` and `DigestRun` whole at about 0.8 scale, and the
ChatGPT and News Site boxes of `Landscape`, `Containers` and `Security` cropped
at full export resolution. Every changed description still fits its box in five
lines and no label overlaps anything new, so the `Context`, `Landscape`,
`Containers` and `Security` rows are upgraded. The `DigestRun` and
`ProductionDeployment` rows keep their recorded flaws, which this change does
not touch.

On 2026-12-04 (ADR 18) the descriptions of ChatGPT and of the News Site changed
again: ChatGPT also searches the digests, and the JSON API is gone from the
News Site's description. No element or relationship was added or moved, and
both descriptions are shorter than before. The views were exported the same day
and looked at: `Context` whole at about 0.8 scale, the ChatGPT box of
`Containers` cropped at full export resolution, and `Containers`, `Landscape`
and `Security` whole at about half scale. The ChatGPT description fits its box
in five lines and the News Site description in four, and neither overlaps
anything. Half scale is not reading size, so no register row is upgraded.

ADR 17 (accepted 2026-12-03, merged after that check) turned the external system
Claude into Codex, took the Claude API retry and Microsoft Entra ID out of the
model, and gave the runner a second arrow to Key Vault for the Codex login.
`Landscape`, `Context`, `Security`, `DigestRun` and `Delivery` draw those
changes and none has been rendered or looked at with them, so their rows say so
and record the last real check; for the first three that is the 2026-12-04 check
above, made on the model before this change. `Containers` and
`ProductionDeployment` do not draw them and are unchanged. Not rendered, so no
row is upgraded.

## Decisions

| ADR | Decision | Status |
|---|---|---|
| 1 | [Pin the unofficial X client to an exact version and audit every bump](decisions/0001-pin-unofficial-x-client.md) | Accepted |
| 2 | [Summarize through a fallback chain rather than a single model](decisions/0002-summarizer-fallback-chain.md) | Accepted; OpenRouter provider superseded by ADR 9; the chain itself superseded by ADR 17 (provenance stays) |
| 3 | [Keep SQLite as the system of record and D1 as a disposable copy](decisions/0003-sqlite-is-the-source-of-truth.md) | Accepted |
| 4 | [Deliver through independent channels, and keep email implemented](decisions/0004-multi-channel-delivery.md) | Accepted |
| 5 | [Forward relay-lane posts verbatim, with no summarization](decisions/0005-relay-forwards-verbatim.md) | Accepted |
| 6 | [Release by git tag, deploy by pin bump from a separate repository](decisions/0006-release-by-tag-and-pin.md) | Accepted; deployment ownership superseded by ADR 7 |
| 7 | [Run digest as app-owned Azure jobs with leased SQLite snapshots](decisions/0007-run-digest-as-azure-jobs.md) | Accepted; state/vault ownership amended by ADR 8; in production since 2026-10-08 |
| 8 | [Isolate digest Azure state and secrets](decisions/0008-isolate-digest-azure-state-and-secrets.md) | Accepted for state/vault; deployed with ADR 7 |
| 9 | [Fall back to the Claude API over workload identity federation](decisions/0009-fall-back-to-the-claude-api-over-workload-identity-federation.md) | Superseded by ADR 17 (2026-12-03); it was implemented and proven by one smoke test, no real fallback served a digest |
| 10 | [Route blocked collectors through egress proxies on Cloudflare Workers](decisions/0010-route-blocked-collectors-through-egress-proxies.md) | Accepted for Polymarket; Reddit part superseded by ADR 11, then ADR 12 (Worker path failed 2026-10-22) |
| 11 | [Move Reddit to a homelab proxy behind Cloudflare Access](decisions/0011-move-reddit-to-a-homelab-proxy.md) | Superseded by ADR 12 (accepted 2026-10-22; built, then its premise was disproved on 2026-10-23) |
| 12 | [Retire Reddit collection](decisions/0012-retire-reddit-collection.md) | Accepted 2026-10-23; code removal and operator teardown follow |
| 13 | [Serve the digest to ChatGPT through an MCP connector](decisions/0013-serve-the-digest-to-chatgpt-through-an-mcp-connector.md) | Accepted 2026-11-22; connector live, scheduled-task use unverified; amended by ADRs 15, 16 and 18 (the JSON API it left deployed is removed) |
| 14 | [Checkpoint changed chunks instead of full bundles](decisions/0014-checkpoint-changed-chunks-instead-of-full-bundles.md) | Accepted 2026-11-26; released with the default (`bundle`), switching to `objects` is a separate infra change |
| 15 | [Serve the positions and patreon lanes through the MCP connector](decisions/0015-serve-the-positions-and-patreon-lanes-through-the-mcp-connector.md) | Accepted 2026-12-02; live, positions lane observed, patreon lane and ChatGPT read not yet observed |
| 16 | [Serve the window digests through the MCP connector](decisions/0016-serve-the-window-digests-through-the-mcp-connector.md) | Accepted 2026-12-04; amends ADR 13; deployed 2026-12-04, no ChatGPT call to the new tools observed yet; amended by ADR 18 |
| 17 | [Summarize with Codex on the ChatGPT subscription login](decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md) | Accepted 2026-12-03; live since 2026-12-04, the `daytime` and `evening` digests of that day were summarized by Codex; a stored login refresh is not yet observed |
| 18 | [Extend the MCP connector and remove the JSON API](decisions/0018-extend-the-mcp-connector-and-remove-the-json-api.md) | Accepted 2026-12-04; amends ADRs 13 and 16; not merged or deployed, no ChatGPT call to the new tools observed, scheduled-task use unverified |

New ADRs use [the template](templates/adr.md) and keep the `NNNN-short-title.md`
numbering without gaps.

## Documents

| Area | Documents |
|---|---|
| Narrative (opens the tab and the PDF) | [01 overview](overview/01-notification-digest.md) · [02 scope](overview/02-scope.md) · [03 stakeholders](overview/03-for-stakeholders.md) · [04 CTO](overview/04-for-the-cto.md) · [05 engineers](overview/05-for-engineers.md) · [06 operators](overview/06-for-operators.md) · [07 glossary](overview/07-glossary.md) |
| Requirements | [Constraints](requirements/constraints.md) · [quality attributes](requirements/quality-attributes.md) · [assumptions](requirements/assumptions.md) |
| Principles | [Architecture principles](principles/architecture-principles.md) |
| Security | [Security architecture](security/security-architecture.md) · [trust boundaries](security/trust-boundaries.md) · [data classification](security/data-classification.md) |
| Data | [Data architecture](data/data-architecture.md) · [data ownership](data/data-ownership.md) |
| Integration | [Integration architecture](integration/integration-architecture.md) |
| Deployment | [Deployment architecture](deployment/deployment-architecture.md) · [environments](deployment/environments.md) |
| Reliability | [Availability](reliability/availability.md) · [backup strategy](reliability/backup-strategy.md) · [disaster recovery](reliability/disaster-recovery.md) |
| Observability | [Observability architecture](observability/observability-architecture.md) |
| Risks | [Architecture risks](risks/architecture-risks.md) · [technical debt](risks/technical-debt.md) |
| Roadmap | [Current state](roadmap/current-state.md) · [target state](roadmap/target-state.md) · [transition plan](roadmap/transition-plan.md) |

## Working on the model

```bash
make check
```

`make check` parses and inspects the workspace with the pinned Structurizr
image; it needs Docker. `make docs` runs the mechanical half of the
[docs-sync](../../.agents/skills/docs-sync/SKILL.md) audit. `make view` serves
the workspace locally for a visual review, and `make export` writes SVG, PNG and
Mermaid into `generated/`, which is gitignored.

Model fragments live in `model/` and are included in order from
[`workspace.dsl`](workspace.dsl). `model/styles-shared.dsl` is copied unchanged
from development-base and must stay that way; this repository's layer mapping
lives in `model/styles.dsl`.
