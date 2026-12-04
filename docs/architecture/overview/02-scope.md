## Scope

### In scope

- Collecting new items from the owner's own accounts and from public feeds.
- Keeping enough state to guarantee that a re-run duplicates nothing.
- Summarizing a window of items into a digest with the Codex CLI, and handling
  a failed model call: there is no fallback provider, so the step fails and the
  items wait for the next run ([ADR 16](https://github.com/Dezoxy/notification-digest/blob/main/docs/architecture/decisions/0016-summarize-with-codex-on-the-chatgpt-subscription-login.md)).
- Delivering that digest to the channels the owner actually reads, and serving
  the public archive that one of those channels is.
- The Cloudflare Worker in `workers/news-site/`, because it is a delivery
  channel of this system and lives in this repository.
- The Azure Container Apps jobs, storage, Key Vault and alerts that run the
  digest in production, declared in `infra/azure/` and deployed by the
  workflows in this repository.

### Out of scope

| Not covered here | Where it lives instead |
|---|---|
| The Azure subscription, tenant and identity provider the jobs run under | Microsoft Azure and Microsoft Entra ID; the resources inside them are in scope |
| The retired homelab VM, the Proxmox node and the home network | The separate `homelab` repository. The VM ran production until 2026-10-08 and no longer runs the digest |
| Anything that happens inside a source platform | Telegram, X, Patreon, Polymarket, Hacker News and the feed publishers |
| Model behaviour and pricing | The model provider (OpenAI): the owner's ChatGPT subscription is a flat fee, and its usage limit is the provider's |
| The Cloudflare Worker that relays Polymarket requests (`polymarket-proxy`) | The owner's `toom-edge` repository, deployed outside this repository's Terraform; the digest's dependence on it is in scope ([ADR 10](https://github.com/Dezoxy/notification-digest/blob/main/docs/architecture/decisions/0010-route-blocked-collectors-through-egress-proxies.md)). The Reddit proxies in `toom-edge` and `toom-macmini-homelab` are removed ([ADR 12](https://github.com/Dezoxy/notification-digest/blob/main/docs/architecture/decisions/0012-retire-reddit-collection.md)) |
| The content itself | Third parties wrote it; this system summarizes and links to it ([C-04](https://github.com/Dezoxy/notification-digest/blob/main/docs/architecture/requirements/constraints.md)) |

### Deliberately not built

These are decisions, not gaps. Each one is a consequence of a single owner and
a single region.

- **No high-availability or failover tier.** See
  [availability](https://github.com/Dezoxy/notification-digest/blob/main/docs/architecture/reliability/availability.md).
- **No staging environment.** There is production and there is a local
  throwaway run; see [environments](https://github.com/Dezoxy/notification-digest/blob/main/docs/architecture/deployment/environments.md).
- **No multi-tenancy, no accounts, no login on the public site.** The site
  publishes; it does not authenticate readers.
- **No on-call, paging or metrics stack.** One e-mail alert, for a failed run,
  is the whole of it. What failure
  actually looks like is described honestly in
  [observability](https://github.com/Dezoxy/notification-digest/blob/main/docs/architecture/observability/observability-architecture.md).
