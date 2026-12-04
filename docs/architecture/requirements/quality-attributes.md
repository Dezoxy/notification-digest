## Quality attributes

What "good" means here, and how it is measured. Where a target has never been
measured, the row says so: a target is not a result.

| ID | Attribute | Target | Evidence |
|---|---|---|---|
| QA-01 | **Idempotency** — a re-run over the same window must not duplicate items or re-deliver a digest | Absolute. This is a repository hard rule, not a goal | Enforced by the per-source cursor contract in the state database and covered by the test suite |
| QA-02 | **Freshness** — a digest covers the window that just closed | A run starts on its schedule and delivers within the same run | Cron schedules are declared in `infra/azure/main.tf`, and no alert flags a job that did not run; end-to-end latency has **not** been measured |
| QA-03 | **Silence when nothing happened** | The positions lane sends nothing when no tracked project moved materially | Implemented as an explicit NO-SIGNAL contract in its prompt |
| QA-04 | **Summarization availability** — a model refusal or outage must not lose a window | A failed model call fails that step and the items wait for the next run, so the window is delayed, not lost. Only translation retries, once, on a refusal. The digest records which model produced it | There is no fallback model since [ADR 16](../decisions/0016-summarize-with-codex-on-the-chatgpt-subscription-login.md); the unsent items are kept by the state contract and per-digest provenance is implemented ([ADR 2](../decisions/0002-summarizer-fallback-chain.md)). Not yet observed on the Azure jobs ([RISK-016](../risks/architecture-risks.md)) |
| QA-05 | **Recoverability** — the state database survives loss of the runtime state | RPO ≤ 24h, from the daily 04:15 UTC `backup` job; RTO is manual and unmeasured | The `backup` job is scheduled, and a failed run is alerted; `daytime` reports one that never ran after 26 hours. A restore from the backup account has **not** been exercised. The restore test done on the VM does not carry over ([backup strategy](../reliability/backup-strategy.md)) |
| QA-06 | **Run availability** — a missed run is tolerable, a duplicate delivery is not | No target for uptime. QA-01 outranks this row wherever the two compete | Runs are serialized by a Blob lease on the state manifest so two never share one account session; real contention between two overlapping runs has **not** been tested |
| QA-07 | **Cost** — summarization spend stays bounded per run | No hard cap is enforced in code | No metered path exists: every call runs on the flat-fee ChatGPT subscription ([ADR 16](../decisions/0016-summarize-with-codex-on-the-chatgpt-subscription-login.md)). The exposure is the subscription's usage limit, which is accepted and unmeasured ([RISK-004](../risks/architecture-risks.md)) |
