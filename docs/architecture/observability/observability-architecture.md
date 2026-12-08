## Observability Architecture

Container Apps jobs write structured logs to stdout and record their exit
status. Azure Log Analytics collects the console and platform logs. The
[cutover runbook](../../azure-migration.md#move-job-alerts-to-grafana)
defines how Grafana on the Mac mini takes over job alerting. Azure Cost
Management retains the resource-group budget with its emails disabled.

The previous homelab VM ran the jobs until 2026-10-08 and shipped its journal
to Loki. The production jobs now run in Azure.

### What exists

| Signal | Mechanism | Where it goes |
|---|---|---|
| Exit code | `sys.exit(0)` success, `sys.exit(1)` a collector (other than supplementary Hacker News) or delivery leg failed, `sys.exit(2)` a configuration error before any work started (`digest/main.py`) | The Container Apps job execution that ran the container records it as that execution's result. The wrapper `digest/cloud_run.py` adds its own line per execution: `cloud_job event=success`, `failure`, `skipped`, `already_completed` or `not_due` |
| Human-readable logs | Python `logging`, `basicConfig(level=INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)` (`digest/main.py`) | Container stdout and stderr, collected by the Container Apps environment into one Log Analytics workspace (console and system logs) |
| `run_summary` (one JSON line per run) | `logger.info("run_summary %s", json.dumps({...}))`, emitted from every run mode (window, daily, weekly, patreon, positions) | Same path. Fields include mode, per-collector or per-source-digest status, item counts, and whether delivery succeeded |
| `digest_delivery` (one JSON line per digest handled) | `digest/deliver.py`, logged once per digest with a per-channel (`email`/`site`/`telegram`) outcome | Same path |
| Platform events | Container Apps system logs: image-pull failures, crashing containers, failed executions | Same workspace |

The workspace keeps logs for 30 days, in West Europe, with a daily ingestion
quota: if the quota is exceeded, logs are dropped. The volume against that quota
has not been measured over a long enough period to say it is sufficient.

Both structured lines are explicitly designed, by this codebase's own
convention (dozens of comments across `digest/main.py`, `digest/deliver.py`,
`digest/summarize.py`, `digest/collectors/rss.py`, `digest/collectors/x.py` name
it directly), to be queryable. Those comments still say "Loki" because they were
written for the VM; the lines are queried in Log Analytics now. The comments
have not been reworded, and nothing in the code depends on the log backend.

### What the exit code and the log lines are trusted to do

The application's own code is explicit that the exit code is meant to be the
*only* signal an alert acts on: `digest/main.py`'s docstrings state outright
that "ANY non-supplementary collector failure must surface as a non-zero exit"
even on a run that delivers nothing at all (Hacker News is supplementary: its
failure shows the banner and `run_summary` but does not fail the run), and every
`run_summary`/`digest_delivery` line is described in the same comments as being
for the log backend, "not the alert signal itself." The wrapper's
`cloud_job event=failure` and `cloud delivery uncertain` lines are the
application signals for Grafana. Platform system logs cover failures before
the wrapper can report an outcome.

### Alerts and budget

Grafana is the designated source for job alerts after the cutover. The
[runbook](../../azure-migration.md#move-job-alerts-to-grafana) lists the job
signals, notification verification and order of operations. The Mac mini and
its Azure datasource must be available to evaluate those rules.

The monthly Azure budget remains visible in Cost Management. Both email
thresholds are disabled in
[`infra/azure/monitoring.tf`](../../../infra/azure/monitoring.tf). The budget
covers the application resource group. The backup and Terraform-backend groups
have separate costs.

The Azure `freshness` rule was removed in November 2026. Its last four
notifications followed Azure `failures` notifications by about two hours.
On 2026-10-10, the Azure `failures` rule alerted on a daytime synthesis
failure. These observations preceded the Grafana cutover.

### How a failure actually becomes visible

In order of what is actually known to happen, most to least reliable:

1. **The digest doesn't arrive**, or arrives late, on Telegram or the news site.
   The owner is the only reader, so this is noticed directly and immediately for
   the channels the owner checks.
2. **The digest arrives with a failure banner** for a specific source —
   window-mode partial failures are deliberately visible in the delivered
   content itself (README, `digest/main.py`), not just in logs.
3. **The Container Apps job execution history** and its Log Analytics lines,
   checked by hand, show a failed or skipped run and its log lines (including
   `run_summary`/`digest_delivery`) if the owner goes looking.
4. **A Grafana notification** after the cutover checks have passed.

### Gaps — explicitly not covered

- **No metrics.** No counters, gauges, or histograms; no request-rate, latency,
  or resource-usage signal (there is no request rate — see
  [availability.md](../reliability/availability.md)).
- **No tracing.** A single sequential process per run has little need for
  distributed tracing, but there is also no correlation ID threading a run's log
  lines together beyond timestamp proximity within one execution's logs.
- **No dashboard.** No Azure workbook or equivalent is defined for this service.
- **Generic failure stages need log investigation.** Failure dimensions identify
  the job and known stage only.
- **Skipped slots are quiet.** A cursor-based job that skips a slot because the
  lease was busy exits 0 and logs a `skipped` line; a job that never starts logs
  nothing. Both depend on Grafana's schedule coverage. The `daytime` job
  reports a `backup` older than 26 hours as a failure.
- **Log retention is 30 days and quota-bound.** Nothing older than that is
  queryable, and a day over quota loses logs.
- **Per-collector failures are not surfaced anywhere except the log lines and
  the delivered digest's own banner.** There is no running count of "how often
  has collector X failed this month."
- **No business-level metrics** (item volume trends, token
  usage per run) are tracked or exported anywhere, despite
  [QA-07](../requirements/quality-attributes.md) naming cost as a quality
  attribute and [RISK-004](../risks/architecture-risks.md) tracking the
  summarization exposure. No metered summarization spend exists: the model
  calls run on a flat-fee subscription ([ADR 17](../decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md)). The
  signals are log lines: `codex usage: model=... input_tokens=...
  output_tokens=...` after each call (the subscription reports no cost),
  `codex_login event=stored` when a refreshed login was saved, and, when the
  login cannot be restored or stored, a failure line with
  `failure_stage=codex_login` (`CodexLoginUnavailable` or
  `CodexLoginNotStored`). A failed model call is the `summarization` failure
  signal for Grafana. Nothing warns before the subscription's usage limit is
  reached; the first sign is that failure.

### Where this fits

See [deployment-architecture.md](../deployment/deployment-architecture.md) for
where the container and its logs physically run, and
[availability.md](../reliability/availability.md) for how detection interacts
with "a missed run is tolerable, a duplicate delivery is not."
