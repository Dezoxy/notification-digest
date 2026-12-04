## Assumptions

Each row is believed, not proven. An assumption that breaks is a change of
architecture, not a bug, so each one names what would break and what it would
cost to find out.

| ID | Assumption | If it is false | How it would surface |
|---|---|---|---|
| A-01 | The owner's personal Telegram and X sessions stay valid until deliberately rotated | Collection stops for that source until the owner re-authenticates by hand | The source silently returns nothing, or the collector records an auth failure and backs off |
| A-02 | The unofficial X client keeps working against a site that can change without notice | The X lane stops; nothing else is affected | Collector errors after an upstream site change, historically a broken transaction-ID signing step |
| A-03 | The site database is disposable and can be rebuilt from the Azure state database at any time | A rebuild would lose published history that exists nowhere else | Only discovered during a rebuild; the assumption is currently untested end to end ([TD-002](../risks/technical-debt.md)) |
| A-04 | The Azure subscription's access control holds: the jobs expose no listener, and the runner and backup-writer identities, the digest Key Vault, the state accounts and the deploy path are reachable only through the owner's own Entra account and `main`-protected workflows. Restated 2026-10-08; until then the same assumption covered the home LAN and the VM | Every personal session secret and the whole state bundle are exposed | No detection exists inside this system; it depends on the owner's Entra account, the role assignments and the repository's branch protection |
| A-05 | The summarizer's login (the Codex login in Key Vault, [ADR 17](../decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md)) keeps working until the owner replaces it. The CLI rewrites it when it refreshes its tokens, and the jobs store the refreshed file back | Model calls fail until the owner seeds a new login; there is no fallback provider and no automatic recovery, so digests are not produced and the items wait for the next run that has a working login | The failure alert fires on the `summarization` failure, and the job logs `codex_login` lines, observed since 2026-12-04 as `event=unchanged` on every run. An expired login and its alert are not yet observed on the Azure jobs |
| A-06 | Third-party sources keep their content reachable without a paid API | The affected collector stops; the design has no budget line to replace it | A collector starts returning empty or unauthorized results |
