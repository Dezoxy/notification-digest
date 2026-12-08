# 17. Summarize with Codex on the ChatGPT subscription login

Date: 2026-12-03

## Status

Accepted

Supersedes [9. Fall back to the Claude API over workload identity federation](0009-fall-back-to-the-claude-api-over-workload-identity-federation.md)
and, with it, the chain design of
[2. Summarize through a fallback chain rather than a single model](0002-summarizer-fallback-chain.md):
there is one model call and no fallback provider. The per-digest provenance of
ADR 2 stays.

Decided and implemented on 2026-12-03. The change is not image-only, so the
release guard refuses the automatic deploy; it was applied once by hand on
2026-12-04 at 09:34 UTC. See [the runbook](../../azure-migration.md#codex-login).
Observed that day: the `daytime` run at 12:00 UTC and the `evening` run at
18:00 UTC were summarized by Codex (`gpt-6.2-sol`, translation on
`gpt-6.1-terra`) and ended `cloud_job event=success`, and every run restored
the login from the real vault and logged `codex_login event=unchanged`. Not yet
observed: a refreshed login stored back.

## Context

Until now every model call ran `claude -p` on the owner's flat-fee subscription
and, when that failed, fell back to the Claude API over federation
([ADR 9](0009-fall-back-to-the-claude-api-over-workload-identity-federation.md)).
The owner has moved from Claude to Codex across all projects, so the
summarizer moves too.

Codex has no long-lived subscription token. Its login is a file, `auth.json`,
which the CLI rewrites whenever it refreshes its tokens. A copy that is never
written back stops working, and two copies of one login invalidate each other.

## Decision drivers

- Flat fee only: no API key, no pay-per-token path.
- [C-01](../requirements/constraints.md): no new always-on service.
- The prompt is built from scraped Telegram and X text and `codex exec` runs a
  coding agent, so the agent must have nothing to act with.
- A login that is refreshed by the CLI must have exactly one writer at a time.
- An account-wide credential should sit where it is versioned and audited.

## Considered options

1. **`codex exec` on the subscription login, kept in Key Vault and written back
   under the existing state lease.** Chosen.
2. **The same plus an OpenAI API fallback (stored key or federation).**
   Rejected: the owner wants subscription only, no stored key and no
   pay-per-token path.
3. **Keep Claude and Codex behind a provider flag.** Rejected: the owner chose
   to replace outright. Rollback is a revert and the previous image.
4. **Keep the login in the runtime Blob state next to the SQLite bundle.**
   Rejected: an account-wide credential belongs in the vault (versions, access
   log, one narrow role), not in a bundle that is also copied to the backup
   account.
5. **An Azure Files share mounted as `CODEX_HOME`.** Rejected: it needs a
   storage account key, which the stack has avoided.

## Decision

Option 1. Every model call is one `codex exec` (`digest/codex_cli.py`), pinned
in the `Dockerfile` and bumped by Renovate. There is no fallback provider: a
call that fails (usage limit, timeout, refusal, empty output) fails that step,
the run reports the failure `summarization`, Grafana can evaluate the failure signal and the
items wait for the next run. Only translation retries, once, on a second model
and only after a refusal. Translation, verification and context primers stay
soft-failing steps. The model, timeout and effort are `CODEX_*` settings and
replace the `ANTHROPIC_*` and `CLAUDE_*` ones.

**Lockdown.** The subprocess runs a read-only sandbox, ignores user config and
rules, is ephemeral and starts in an empty temporary directory. Web search is
off except in the verify call, and the features `shell_tool`, `unified_exec`,
`browser_use`, `computer_use`, `apps`, `plugins` and `memories` are disabled by
name. An unknown name is a hard CLI error, so CI checks the list against the
pinned CLI. The subprocess receives `PATH`, `HOME` and `CODEX_HOME` only: no
secret and no managed-identity endpoint. With no shell the agent has no tool to
read `auth.json`; in the verify call the web tool can leak only what is already
in the prompt.

**Login.** One Key Vault secret, `digest-codex-auth`. After a job holds the
state lease and has restored the state, `digest/cloud_run.py` restores the
login. Before it releases the lease it stores a changed file back as a new
secret version, only if the vault still holds the version it restored. This
runs in the seven jobs that call the model (all but `relay` and `backup`). The
lease admits one job at a time, which is what makes one login safe for all of
them. The runner identity gains Key Vault Secrets Officer on that one secret.
If the login cannot be restored the job still collects and keeps its state, and
its model calls fail.

## Consequences

Positive:

- No metered billing path exists, and Microsoft Entra ID is no longer part of
  any model call. The five federation identifiers and the API client are gone.
- The login has one writer at a time without a new lock, and every version is
  in the vault.

Negative / accepted trade-offs:

- **The vault holds a credential for the whole ChatGPT account**, not a token
  limited to model calls, and the runner can write it.
- **The exposure moved from API spend to the subscription's usage limit.** When
  it is hit, digests fail until it resets, because nothing falls back.
- **Collected Telegram and X text now goes to OpenAI** under the ChatGPT
  account's terms, where it went to Anthropic before. It is not EU-pinned. The
  owner must check the account's data controls (model training off).
- **A job killed after the CLI refreshed the login and before the store loses
  that refresh.** The next job then needs a newly seeded login. There is no
  automatic recovery when the login expires either; the owner seeds a new one
  (runbook, "Seed or replace the login").
- Old digests keep their Claude and OpenRouter provenance, and the news site
  still renders it. The `fallback` field stays and is false for new digests.

Not verified yet:

- A refreshed login stored back to the real vault. The restore is observed on
  every run since 2026-12-04; the store-back was tested with a fake vault only.
- The CLI's wording for a refusal and for a usage limit has not been observed.
  The patterns that classify them are guesses, so the translation retry may
  not trigger on a real refusal.
- Output quality has not been compared with the Claude digests
  (`scripts/replay_digest_prompts.py` exists for that).
- The image build and `make check` were not run locally: both need Docker.
- Verified locally: lint, the unit tests, and one live summarize, translate and
  web-verify call through the real CLI.

## Risks

- [RISK-004](../risks/architecture-risks.md) and
  [RISK-005](../risks/architecture-risks.md) described the fallback spend and
  the all-models refusal case. Both are changed by this decision and are
  updated in the risk register, not here.

## Related

- Requirements: [C-01](../requirements/constraints.md),
  [C-08](../requirements/constraints.md)
- Architecture views: the external system `anthropic` is now `codex`, the
  Claude API retry and `entra` are removed, and the runner has a second arrow to
  Key Vault for the login. See the view register in the
  [architecture index](../README.md).
- Other ADRs: supersedes
  [9. Fall back to the Claude API over workload identity federation](0009-fall-back-to-the-claude-api-over-workload-identity-federation.md);
  replaces the chain of
  [2. Summarize through a fallback chain rather than a single model](0002-summarizer-fallback-chain.md);
  builds on [7. Run digest as Azure jobs](0007-run-digest-as-azure-jobs.md)
- Operations: [Codex login runbook](../../azure-migration.md#codex-login)
- Source: `digest/codex_cli.py`, `digest/codex_auth.py`, `digest/cloud_run.py`
