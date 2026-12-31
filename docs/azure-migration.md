# Azure digest migration and operations

Status on 2026-10-09: the cutover happened on 2026-10-08. The digest's VM
timers were drained and stopped, the state was handed to Azure and the Azure
schedules were enabled, so production runs here and no longer on `01-myapps-vm`.
This runbook keeps the cutover procedure as the historical record and the
template for any rebuild, and it owns the operating and recovery procedures.
Still open: the seven-day observation, an exercised restore from the backup
account, and measured cost. Returning execution to the VM is outside the plan.

Production runs the existing release image as nine finite Container Apps Jobs
in West Europe, with 0.5 vCPU, 1 GiB, no platform retries and a 50-minute
platform timeout. The runner allows at most ten minutes waiting
for the lease and 35 minutes of active work, then fences the process group.
Since 2026-12-03 every model call is `codex exec` on the ChatGPT subscription
login, with no fallback provider (see [Codex login](#codex-login) and
[ADR 17](architecture/decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md));
the rest of this paragraph is the cutover record of the Claude CLI it replaced.
The cutover preserved `CLAUDE_CODE_OAUTH_TOKEN` subscription authentication,
models, effort, prompts, translations and verification; fallbacks moved from
OpenRouter to the Claude API over workload identity federation (no key;
[ADR 9](architecture/decisions/0009-fall-back-to-the-claude-api-over-workload-identity-federation.md)).
The owner
requested the current Claude CLI, so the migration image then pinned **2.1.294**
(the official npm latest and Anthropic release verified on 2026-10-08). That
release requires Node >=22: the Dockerfile copies Node/npm from the official
Node 22 Bookworm image pinned by tag and digest, with only its runtime libraries.
The measured VM baseline remains **2.1.284**; its production image and the
separate homelab global CLI pin have not been updated by this preparation.
The temporary Renovate hold is removed; its existing custom manager can again
propose ordinary CLI updates. A build/version/help smoke without credentials
checks installation, not authentication or editorial equivalence. Azure pilot
checks must still prove subscription access, summarization, HU translation,
verification, fallbacks and output quality on 2.1.294 before activation.
Local ARM64 image build passed with Node 22.23.3 and npm 10.9.9. A fresh CI
build for the deployment platform remains required; no live model calls have
been run for this update. Remeasure runtime/memory, state transfers and total
cost on the new CLI during the Azure pilot: old VM sizing is a baseline, not
proof that the new image has identical resource use.

Status on 2026-10-09: the schedules were activated on 2026-10-08, so the
paragraph above is the record of what was planned, not a pending gate. The CLI
and Node pins have since moved on through Renovate; the `Dockerfile` is the
source. Recorded since activation: scheduled digests summarized through the
subscription CLI on the Azure jobs, and the Claude API fallback smoke test
passing on the released image. Not recorded here: Hungarian translation, the
daily verification pass, an output-quality comparison with the VM, and measured
runtime, memory or cost.
A hosting change does not remove subscription contention with other
applications using the same account.

Status on 2026-12-03: the model calls moved from the Claude CLI to the Codex
CLI on a ChatGPT subscription login, and the Claude API fallback was removed
([ADR 17](architecture/decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md)).
The paragraphs above stay as the record of the cutover; what runs now is in
[Codex login](#codex-login). Not recorded yet: a scheduled digest summarized by
Codex on the Azure jobs, the login round trip against the real vault, and an
output-quality comparison with the Claude digests.

## Subscription, state and secret ownership

Use the existing Azure subscription for this single-owner workload. Choose its
subscription ID explicitly: several subscriptions can have the same display
name. A new subscription would add billing/access setup without solving a
current requirement. Reconsider it for a different owner, separate billing,
organization policy or subscription quotas. Isolation here uses dedicated
resource groups, managed identities and narrowly scoped roles.

Both kinds of state live in Azure:

| Store | Purpose | Ownership and access |
|---|---|---|
| Runtime Blob Storage in the app resource group | Canonical SQLite/cookie/archive state generations (legacy bundles or chunked snapshots, see [State formats and rollout](#state-formats-and-rollout)) and retained backups | Terraform manages resources; runner has Blob Data Contributor on `digest-state` only |
| Separate Blob Storage in a backend resource group | Terraform state and Blob-lease locking | Bootstrapped outside the app stack; deployment identity has access to `terraform-state`; runner has none |
| Separate backup account/resource group | Daily independent runtime bundle/manifest copies | App Terraform creates the resources; only the backup job has the backup-writer identity; ordinary runner/pruner cannot access it |
| Dedicated digest Key Vault in the app resource group | The Codex login, sessions, publication/collector credentials and GHCR pull token | Terraform manages the vault and roles, never secret values; runner has Secrets User on this vault only, plus Secrets Officer on the one Codex login secret |

The runtime manifest is authoritative between jobs; `/data` is the temporary
working copy during an execution. Terraform state is separate from application
state. This stack uses the Azure `azurerm` backend, replacing the original HCP
Terraform choice. The homelab repository's HCP workspaces stay unchanged.

## Bootstrap the Azure Terraform backend

Prepare a dedicated West Europe backend resource group and globally unique
storage account through the established Azure administrative process. Its
lifecycle is independent of the app Terraform stack: retain it during app
changes and recovery. Protect the backend resource group with a `CanNotDelete`
management lock. Record its ownership, permissions and recovery settings
in the deployment record. These commands create resources and grant access;
review the selected subscription, names and principals before executing them.
They are preparation instructions, not actions already performed.

```sh
export AZURE_SUBSCRIPTION_ID=YOUR_CHOSEN_SUBSCRIPTION_ID
export DIGEST_BACKEND_RESOURCE_GROUP=notification-digest-terraform-westeurope
export DIGEST_BACKEND_STORAGE_ACCOUNT=YOUR_UNIQUE_BACKEND_ACCOUNT
export DIGEST_DEPLOY_PRINCIPAL_ID=YOUR_GITHUB_OIDC_SERVICE_PRINCIPAL_OBJECT_ID
export DIGEST_BOOTSTRAP_PRINCIPAL_ID=YOUR_OPERATOR_OBJECT_ID
az account set --subscription "$AZURE_SUBSCRIPTION_ID"
az group create --name "$DIGEST_BACKEND_RESOURCE_GROUP" --location westeurope
az lock create --name protect-digest-tfstate --lock-type CanNotDelete \
  --resource-group "$DIGEST_BACKEND_RESOURCE_GROUP"
az storage account create --name "$DIGEST_BACKEND_STORAGE_ACCOUNT" \
  --resource-group "$DIGEST_BACKEND_RESOURCE_GROUP" --location westeurope \
  --sku Standard_LRS --kind StorageV2 --min-tls-version TLS1_2 \
  --allow-blob-public-access false --allow-shared-key-access false
az storage account blob-service-properties update \
  --account-name "$DIGEST_BACKEND_STORAGE_ACCOUNT" \
  --resource-group "$DIGEST_BACKEND_RESOURCE_GROUP" \
  --enable-versioning true --enable-delete-retention true --delete-retention-days 14 \
  --enable-container-delete-retention true --container-delete-retention-days 14
DIGEST_BACKEND_ACCOUNT_ID=$(az storage account show \
  --name "$DIGEST_BACKEND_STORAGE_ACCOUNT" \
  --resource-group "$DIGEST_BACKEND_RESOURCE_GROUP" --query id --output tsv)
az role assignment create --assignee-object-id "$DIGEST_BOOTSTRAP_PRINCIPAL_ID" \
  --role 'Storage Blob Data Contributor' --scope "$DIGEST_BACKEND_ACCOUNT_ID"
# Wait for this role to propagate before the data-plane operation below.
az storage container create --name terraform-state \
  --account-name "$DIGEST_BACKEND_STORAGE_ACCOUNT" --auth-mode login --public-access off
az role assignment create --assignee-object-id "$DIGEST_DEPLOY_PRINCIPAL_ID" \
  --assignee-principal-type ServicePrincipal --role 'Storage Blob Data Contributor' \
  --scope "$DIGEST_BACKEND_ACCOUNT_ID/blobServices/default/containers/terraform-state"
```

Azure-managed encryption is enabled by Storage by default. Verify private
container access, disabled Shared Key, versioning, soft deletion and successful
Entra data-plane access after role propagation. Retain only the operator access
needed by the recovery process. Never fall back to account keys or local state
when Entra access fails. GitHub OIDC authenticates backend access with
`use_azuread_auth=true` and `use_oidc=true`; no HCP token is needed.

GitHub environment secret `AZURE_TERRAFORM_BACKEND_JSON` contains exactly:

```json
{
  "resource_group_name": "notification-digest-terraform-westeurope",
  "storage_account_name": "YOUR_UNIQUE_BACKEND_ACCOUNT",
  "container_name": "terraform-state",
  "key": "notification-digest.tfstate"
}
```

Check the original HCP workspace before initialization. The expected state has
zero managed resources because no production apply occurred during preparation.
If a workspace contains resources, stop and plan an explicit remote-backend
migration; do not initialize a parallel empty state or dump credentials to a
local state file.

These four fields are nonsecret locations, supplied to `terraform init` through
an ignored backend configuration file. Configure them identically for plan and
apply. Do not add tokens, access keys or SAS URLs. Blob state can contain
provider-computed credentials: restrict backend access and treat state versions
and saved plans as sensitive. Test backend recovery separately from runtime
bundle restore; an app backup does not back up Terraform state.

## Prepare configuration and deployment identity

The stack lives in [infra/azure](../infra/azure/). Create separate GitHub deployment
identity/federated credentials for this app. GitHub issues immutable,
ID-based subjects for this repository:
`repo:Dezoxy@OWNER_ID/notification-digest@REPO_ID:environment:azure-plan` and
the same prefix with `:environment:azure-production`, audience
`api://AzureADTokenExchange`. Read the exact prefix from `sub_claim_prefix` in
`gh api repos/Dezoxy/notification-digest/actions/oidc/customization/sub`; the
name-only form `repo:Dezoxy/notification-digest:...` does not match and fails
`terraform init` with `AADSTS700213`. Restrict both environments to `main`. GitHub
offered no required reviewers on this personal repository while it was private,
and the workflow does not rely on them, so approval is a two-step dispatch:
review the saved plan, then dispatch the apply with that plan run's ID. The
apply job fails closed unless that run is a successful `azure-deploy` plan
from `main` at the same commit. The one exception is a merged image-pin
bump, which `release-apply` deploys without a dispatch once its guard
accepts the plan (see [Image upgrades](#image-upgrades)); its federated
credential is the same `azure-production` environment. These repository/Entra
settings are prerequisites, not settings that the workflow YAML can enforce by
itself.

The deployment identity needs Contributor on the app resource group and
permission to grant the runner's container Blob and dedicated-vault Secrets
User roles. Use a constrained Role Based Access Control Administrator assignment
for those grants. The condition should restrict the assignable roles to Storage
Blob Data Contributor and Key Vault Secrets User, and must not add a
principal-type condition: the stack's role assignments do not send
`principalType`, so such a condition rejects them with `AuthorizationFailed`.
The runner's write role on the Codex login is outside that list on purpose, so
the workflow cannot create it; the owner does, once
([Grant the runner write access to the login](#grant-the-runner-write-access-to-the-login)).
Do not give the deployment identity secret-value access to the homelab vault.
The separate secret-copy operator receives only the temporary source-read and
target-write roles needed for the reviewed migration. Bootstrap resource-group
creation and resource-provider registration separately if the deployment
identity is scoped to an existing group. The separate
`notification-digest-backups-westeurope` group also needs Contributor and a
constrained role-assignment grant for its backup-writer identity/container.
Import a precreated backup group as `azurerm_resource_group.backup` into the same
Azure backend before planning. Register `Microsoft.App`,
`Microsoft.Storage`, `Microsoft.KeyVault`, `Microsoft.OperationalInsights`,
`Microsoft.ManagedIdentity`, `Microsoft.Insights` and `Microsoft.Consumption`
through the account's established administrative process. The provider does not
automatically register providers. Import a precreated app resource group into
the Azure backend before a first plan; do not create a local state file. For a
workstation operator using Azure CLI login, initialize the same remote backend
with `-backend-config=use_oidc=false` to override the CI OIDC setting. Keep
`use_azuread_auth=true`, explicit subscription selection and the exact backend
locations. Then import `azurerm_resource_group.digest` using its ARM ID before
the first workflow plan. The import needs the reviewed Terraform variables;
do not improvise defaults or bypass backend access failures.

Supply `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID` as
GitHub environment **variables**, and `AZURE_TERRAFORM_BACKEND_JSON` and
`AZURE_TERRAFORM_VARS_JSON` as GitHub environment **secrets** of `azure-plan`.
The two JSON values hold no credentials but do hold personal data, and this
repository is public: the runner echoes a step's environment into the
world-readable log and does not mask variables, while it does mask secrets.
Both plan and apply environments need the same identity,
subscription and backend locations. `AZURE_TERRAFORM_VARS_JSON` contains reviewed
nonsecret Terraform inputs, including `key_vault_name` and the environment-name
to secret-name map `secret_names`, but **not** `image`, which is pinned in the
tracked [image.auto.tfvars.json](../infra/azure/image.auto.tfvars.json) (see
[Image upgrades](#image-upgrades)). Terraform constructs versionless references
to the new vault. Secret values never enter Terraform inputs or managed secret
resources. Do not configure `TF_API_TOKEN` for this Azure stack.

Azure model and effort settings live in [main.tf](../infra/azure/main.tf).
The tracked settings override existing private `app_env` values on all nine jobs.
Astra uses medium effort for editorial work and low for Hungarian translation.
Verification and context use the same editorial model. The translation refusal
retry stays off. Change these settings through a reviewed Terraform plan and
manual apply. An image-only release cannot apply environment changes.

A GitHub secret cannot be read back, so the working copy of
`AZURE_TERRAFORM_VARS_JSON` is a private file kept outside the repository. To
change a value, edit that file and run:

```sh
gh secret set AZURE_TERRAFORM_VARS_JSON --env azure-plan < path/to/private.json
```

Then plan and apply as before. The same applies to
`AZURE_TERRAFORM_BACKEND_JSON`.

Start from [production.auto.tfvars.example](../infra/azure/production.auto.tfvars.example).
The app configuration was rendered offline from the declared homelab defaults
and host overrides on 2026-10-08. Recheck the baseline against final live
configuration before cutover: collector flags, feeds/allowlists, topics,
model/effort/budgets, translation, verification, context, delivery channels and
the translation retry model. Terraform rejects `ANTHROPIC_*`, `CLAUDE_*` and
`FALLBACK_*` keys in `app_env`: the app would ignore them silently, and a
dropped `CLAUDE_TIMEOUT_SECONDS` would cut the model timeout back to its
default. Azure env values are literal: keep
`$FET,$ASI` as single dollars, unlike homelab Compose env-file escaping.

Choose globally unique names for the runtime storage account, **different**
backup storage account (`backup_storage_account_name`) and digest vault,
plus the alert email; update the budget start to the first day of the deployment
month. Pin a tested migration release image in `image.auto.tfvars.json` before
manually executing any job. The variable default `0.28.0` records the source
baseline and does **not** contain the cloud runner. Activation also requires
`migration_release_verified=true`. The stack rejects floating tags.

The new Standard Key Vault uses RBAC, purge protection and **seven-day soft
deletion**. Decide this before the foundation apply: retention is fixed at vault
creation and enabled purge protection cannot be disabled. A deleted secret/vault
name stays reserved during retention; recover it rather than attempting a purge.
The shorter retention suits these re-issuable credentials while preventing
immediate purge.
The runner has Secrets User access to the dedicated vault and Blob access to its
runtime container; it cannot read backend state, the source vault or the backup
account. Only the backup job receives the additional backup-writer identity. Private
GHCR pulls use a read-packages PAT via a Key Vault-backed registry password
reference; Azure managed identity cannot directly authenticate to GHCR. OAuth,
session strings, cookies and publication credentials never enter Terraform
inputs. AzureRM may store provider-computed Storage/Log Analytics keys in state:
protect backend state and short-lived plan artifacts; do not share binary
plans. Shared Key storage authentication is disabled.

### Public repository

The repository has been public since 2026-10-09. Consequences, each checked
against `.github/workflows/` and `infra/azure/`:

- Workflow logs are readable by anyone, and so are the `azure-plan-*` artifacts
  while they exist (`deployment.tfplan`, `deployment-plan.txt`,
  `production.auto.tfvars.json`, `backend.hcl`). They can include resource
  names, Azure IDs and the nonsecret Terraform inputs.
- The plain job settings in `app_env` are not secrets but several are personal
  (Telegram chat and thread ids, mail addresses). `infra/azure/main.tf` marks
  their values `sensitive()`, so plan and apply logs print `(sensitive value)`
  while the variable names stay readable for review. This matters because job
  variables are an ordered list: inserting one shifts every later entry, and
  Terraform then prints all of them as changed. The first plan after the
  marking shows every job as updated in place with "The value is unchanged".
  The marking is partial. It does not cover the `azure-plan-*` artifact, whose
  `production.auto.tfvars.json` and binary `deployment.tfplan` hold the same
  values in clear for as long as the artifact exists (see below); it does not
  cover `alert_email`, a separate input that still prints when the alert or
  budget resources change; and it does not reach logs written before the
  marking, so delete those runs' logs if they matter. Closing the artifact gap
  means encrypting it with an environment secret before upload.
- Secrets are Key Vault references (`key_vault_secret_id` in
  `infra/azure/main.tf`) and never Terraform inputs, so no Key Vault secret value
  appears in the inputs, the plan text or the logs. The binary `deployment.tfplan`
  also embeds the prior state, so treat it as sensitive even though it is
  downloadable. The storage accounts have shared-key access disabled, so their
  keys are unusable. The Log Analytics workspace shared key (ingestion only) is
  the one provider-computed credential that may appear in a plan; it cannot be
  disabled because the Container Apps environment uses it.
- The exposure window is cut to roughly the length of a run. The `release-apply`
  job of an image-pin run deletes that run's `azure-plan-<run_id>` artifact in a
  final `always()` step, so it is removed after success, failure, a refused
  guard, a noop or a cancellation. The artifact of a manual plan lives until
  that plan is applied (the `apply` job deletes it when it ends, whatever the
  outcome) or at most one day (`retention-days: 1`). Deletion is best-effort: a
  failure raises a `::warning::` and the artifact still expires after one day.
  To delete a manual plan's artifact early, find its id and delete it:

  ```sh
  gh api repos/Dezoxy/notification-digest/actions/runs/PLAN_RUN_ID/artifacts \
    --jq '.artifacts[] | {id, name}'
  gh api -X DELETE repos/Dezoxy/notification-digest/actions/artifacts/ARTIFACT_ID
  ```

- Found and fixed on 2026-12-02
  ([PR #347](https://github.com/Dezoxy/notification-digest/pull/347)): from
  2026-10-09 until then, the `azure-deploy` plan job printed the full nonsecret
  Terraform input JSON and backend JSON in its public log on every plan run.
  They were job-level `env` read from GitHub environment variables, which the
  runner echoes unmasked, and they hold no credentials but do hold personal
  identifiers (mail addresses, Telegram chat ids, resource names). This was
  separate from the plan text, which `sensitive()` already masked. Both values
  are now environment secrets of `azure-plan`, passed to one step only, with a
  log mask registered per value of 8 or more characters, and the two variables
  were deleted. The logs of the 55 affected runs were deleted on 2026-12-02 and
  the remaining deploy-run logs were checked and found clean. Copies fetched by
  third parties while the logs were public cannot be recalled; no credential
  was exposed, so nothing was rotated. The `azure-plan-*` artifact residual
  above is unchanged ([RISK-012](architecture/risks/architecture-risks.md)).

- Runs triggered by fork pull requests get no secrets and no OIDC token (GitHub
  withholds both), and the repository requires maintainer approval for every
  external contributor. No workflow that runs on `pull_request` references an
  environment, a secret or a repository variable, and `azure-deploy` runs only
  from `main`.
- Both deploy environments, `azure-plan` and `azure-production`, are restricted
  to `main` by deployment branch policy.
- The container image `ghcr.io/dezoxy/notification-digest` stays private; Azure
  pulls it with the Key Vault-backed read-packages token.

## Copy digest secrets to the dedicated vault

The reviewed [secret manifest](../infra/azure/secret-migration.json) names the
**17 runtime/registry secrets**. The unused `digest-x-cookies` seed is excluded:
cloud cookie state comes from the transferred live bundle and the guarded
rotation command below, rather than a second vault copy.
Keep names stable; the migration validates and copies the latest values/metadata
to the new vault. It does not delete, modify or rotate source secrets. Shared
homelab failure-notification credentials remain in the source vault because
other services still need them; Azure Monitor uses the configured email action
group. No unrelated homelab secrets belong in the digest vault.

Provision the foundation with `jobs_enabled=false` and `schedules_enabled=false`
first. This creates the vault/storage/identities and monitoring support without
job resources. Container Apps can resolve secret references while creating a
Manual job, so delaying execution alone is insufficient. Then review the
metadata-only preview from
[scripts/migrate_azure_secrets.py](../scripts/migrate_azure_secrets.py). Use the
operator's Azure CLI login; never redirect secret JSON into a file or shell
variable. The tool's default preview prints vault/secret names and presence
status, not values. An explicit `--apply` copies missing secrets in memory;
`--verify` checks
values and metadata without writing or printing values. An existing target is
skipped only when value and enabled/expiry/not-before/tags/content-type metadata
match; any difference fails preflight before writes. Review conflicts and source
metadata before proceeding. Pause credential edits during copy, because Key Vault
does not offer a reliable create-only secret write. Both vaults must use the same
Entra tenant; the operator needs source list/get and target list/get/set access.
Run preview again after any source rotation. Perform the full copy and verify
**immediately before** the Manual-jobs apply, freezing credential edits throughout
that copy and apply. Verify again immediately before the first production start;
if credentials changed, resolve and verify each conflict before proceeding.

### Temporary operator access

Use an administrator authorized to assign these roles. The copy operator is
separate from the GitHub deployment service principal. The following creates
only missing direct, vault-scoped assignments for the signed-in human operator,
and records IDs **only for assignments this procedure created**. Existing direct
assignments are retained; inspect inherited/group access separately. Run in bash,
selecting the intended subscription explicitly:

```bash
set -euo pipefail
export DIGEST_SOURCE_VAULT=kv-homelab-prod-th
export DIGEST_TARGET_VAULT=YOUR_DIGEST_VAULT
export DIGEST_COPY_OPERATOR_ID=YOUR_OPERATOR_ENTRA_OBJECT_ID
az account set --subscription "$AZURE_SUBSCRIPTION_ID"
umask 077
DIGEST_OPERATOR_DIR=$(mktemp -d "${TMPDIR:-/tmp}/digest-operator.XXXXXXXX")
chmod 700 "$DIGEST_OPERATOR_DIR"
DIGEST_SOURCE_SCOPE=$(az keyvault show --name "$DIGEST_SOURCE_VAULT" --query id -o tsv)
DIGEST_TARGET_SCOPE=$(az keyvault show --name "$DIGEST_TARGET_VAULT" --query id -o tsv)
grant_copy_role() {
  local scope="$1" role="$2" marker="$3" existing
  existing=$(az role assignment list --scope "$scope" \
    --query "[?principalId=='$DIGEST_COPY_OPERATOR_ID' && roleDefinitionName=='$role' && scope=='$scope'].id" \
    --output tsv)
  if [ -z "$existing" ]; then
    az role assignment create --assignee-object-id "$DIGEST_COPY_OPERATOR_ID" \
      --assignee-principal-type User --role "$role" --scope "$scope" \
      --query id --output tsv > "$DIGEST_OPERATOR_DIR/$marker"
  fi
}
grant_copy_role "$DIGEST_SOURCE_SCOPE" 'Key Vault Secrets User' source-role.id
grant_copy_role "$DIGEST_TARGET_SCOPE" 'Key Vault Secrets Officer' target-role.id
```

Have the copy operator authenticate as that exact user, then wait for data-plane
RBAC propagation. Do not increase permissions to bypass a propagation failure.
The two roles allow source list/get and target list/get/set, respectively; the
Secrets Officer role also permits deletion, so keep it temporary and use only
the reviewed copy command. These commands do not grant access to the GitHub
runner. After the final full-manifest verification and any authorized conflict
resolution, switch back to the role-assignment administrator and revoke only
the assignments recorded above:

```bash
for marker in source-role.id target-role.id; do
  if [ -s "$DIGEST_OPERATOR_DIR/$marker" ]; then
    IFS= read -r DIGEST_CREATED_ROLE_ID < "$DIGEST_OPERATOR_DIR/$marker"
    az role assignment delete --ids "$DIGEST_CREATED_ROLE_ID"
  fi
done
```

Confirm those assignment IDs are absent, then switch back to the copy operator's
login. Allow
RBAC/token caches to expire and repeat a metadata-filtered read of
`digest-tg-session` in both vaults (`az keyvault secret show --vault-name VAULT
--name digest-tg-session --query id --output tsv`). Expect authorization failure
if the operator has no other secret-read grant; never print `value`. If access
still succeeds, identify inherited, group or pre-existing grants and record the
residual access instead of claiming revocation proved isolation. Do not remove
unrelated grants. Remove the private marker directory after documenting the
assignment IDs and verification outcome.

```sh
# Preview only: the destination vault must already exist.
uv run python scripts/migrate_azure_secrets.py \
  --target-vault YOUR_DIGEST_VAULT --subscription "$AZURE_SUBSCRIPTION_ID"
# After review: copy missing values, then verify without writing.
uv run python scripts/migrate_azure_secrets.py \
  --target-vault YOUR_DIGEST_VAULT --subscription "$AZURE_SUBSCRIPTION_ID" --apply
uv run python scripts/migrate_azure_secrets.py \
  --target-vault YOUR_DIGEST_VAULT --subscription "$AZURE_SUBSCRIPTION_ID" --verify
```

The default source is `kv-homelab-prod-th`; the default manifest is
`infra/azure/secret-migration.json`. `--source-vault` and `--manifest` override
those explicit names. After the 17 copies pass verification, review a second
plan/apply with `jobs_enabled=true` and `schedules_enabled=false` to create the
nine Manual jobs. No source secret removal is part of this procedure.

### Resolve a source rotation before cutover

A differing target is a stop condition by default. Determine which source
version is intended, freeze source/target edits and explicitly authorize replacing
that one target. Do not delete the secret: purge protection would reserve its
name. The tool creates a new version of the exact manifest target in memory,
preserves metadata and verifies it; it cannot replace an unrelated target.
For an authorized Telegram source rotation, for example:

```sh
uv run python scripts/migrate_azure_secrets.py \
  --target-vault YOUR_DIGEST_VAULT --subscription "$AZURE_SUBSCRIPTION_ID" \
  --apply --replace-target digest-tg-session
uv run python scripts/migrate_azure_secrets.py \
  --target-vault YOUR_DIGEST_VAULT --subscription "$AZURE_SUBSCRIPTION_ID" --verify
```

The command is a credential write, not a preview. `--replace-target` requires
`--apply`, selects exactly one configured target, and refuses a missing target.
Record the source/target version IDs and verification result without values.
Other conflicts remain blocked until reviewed individually. Copying an older
source over a deliberately rotated target is not a valid conflict resolution.
After cutover, update the dedicated vault directly using the credential procedure
below; the homelab vault is no longer the source of truth for digest credentials.

## Validate, release and provision disabled jobs

```sh
uv run ruff check .
uv run pytest
terraform fmt -check -recursive infra/azure
terraform -chdir=infra/azure init -backend=false -input=false -lockfile=readonly
terraform -chdir=infra/azure validate
make check
make docs
```

Backend-free init above downloads providers for validation only; it creates no
state and performs no plan/apply. Review and merge application changes; a merge
that touches shipped files is released as the next calendar version
(`vYYYY.M.N`) by `auto-release.yml`, and an explicit `vX.Y.Z` tag can still be
pushed by hand.
Set the tracked image pin to its `X.Y.Z` GHCR tag or digest in a reviewed PR
(Renovate normally opens it; see [Image upgrades](#image-upgrades)). Run
`azure-deploy` with `operation=plan`. Inspect resource ownership, RBAC, cost,
image/configuration, state retention and the dedicated vault. The foundation
plan must contain
**zero jobs** with `jobs_enabled=false`. After secret copy/verification, the
second plan with `jobs_enabled=true` must contain nine **Manual** jobs and only
dedicated-vault references. Jobs must not execute until state bootstrap is
completed and verified.

For each provisioning stage, dispatch `operation=plan`, review the plan
artifact and output, then dispatch `operation=apply` with `plan_run_id` set to
that plan run:

```sh
gh workflow run azure-deploy.yml --ref main -f operation=plan
gh workflow run azure-deploy.yml --ref main -f operation=apply -f plan_run_id=<plan run id>
```

Apply refuses a run that is not a successful `azure-deploy` plan from `main` at
the same commit, and uses that exact saved plan. Artifacts expire after one day,
so an old plan cannot be applied. Only a plan dispatched manually can be applied
this way; the plan of an image-pin push run is consumed by its own guarded
`release-apply` job. Azure tables/KQL, image pull, CLI authentication,
cloud egress and measured resource use remain live pilot checks; validation
does not prove them. Check a subsequent no-op plan for provider drift around
Key Vault-backed job secrets before activating schedules.

## Image upgrades

The whole chain is automatic once jobs exist:

1. A merge to `main` that changes shipped files (`Dockerfile`, `digest/`,
   `prompts/`, `pyproject.toml`, `uv.lock`) starts `auto-release.yml`. It runs
   `ruff` and `pytest`, then tags the next calendar version (`vYYYY.M.N`: UTC
   year, unpadded month, per-month counter from 0, e.g. `v2026.11.0` then
   `v2026.11.1`), creates the GitHub release and calls `release.yml` to build the
   image. The release body opens with a "Dependency changes" section from
   `scripts/release_dependency_notes.py`: Dockerfile pins and shipped Python
   packages (direct or transitive) changed since the previous tag; if it cannot
   be computed the release goes out without it. (A tag created with the
   built-in token does not trigger the tag-push workflow, hence the direct
   call.) Docs-only, workflow-only and infra-only
   merges release nothing, and the pin file is deliberately outside the path
   filter, so a pin bump can never cut a release. A tag pushed by hand is
   respected: later releases continue from the highest tag. A run whose commit
   a release tag already contains releases nothing, so a run delayed behind a
   newer merge cannot give older code a higher version than newer code. If a
   merge to shipped files released nothing because GitHub dropped its push
   event, run `auto-release` by hand (`gh workflow run auto-release.yml --ref
   main`). It releases the tip of `main`, so use it only for that case: on a
   commit a release already contains it does nothing, but after a
   workflow-only merge it would cut a release with no new code in it.
   If the build fails after the tag exists, re-run the failed job: the tag
   stays, no image means no pin PR, and the next release continues from it.
2. Renovate opens a PR that bumps the pin, and GitHub auto-merge (a repository
   setting) merges it once the required checks pass. Renovate wakes on the merge
   to `main`, before the image exists, so after the image push `auto-release`
   ticks the Dependency Dashboard's run-again box to make Renovate run again.
   Every other update opens one PR at a time, but the pin rule in `renovate.json`
   is exempt from those limits (`prConcurrentLimit: 0`, `prHourlyLimit: 0`), so
   the pin PR opens on that run even while other Renovate PRs are open.
   If no pin PR appears, check the Dependency Dashboard issue and Renovate's
   run log before bumping the pin by hand.
3. The merge deploys the image through the guarded apply below.

The image is pinned in one place, the tracked
[infra/azure/image.auto.tfvars.json](../infra/azure/image.auto.tfvars.json), which
Terraform loads automatically. The pin merge is the deploy: a push to `main` that
touches the pin starts `azure-deploy`, whose `plan` job plans as usual and whose
`release-apply` job (environment `azure-production`) applies that same saved plan
only if `scripts/azure_release_guard.py` accepts it.
`release-apply` holds the workflow's concurrency group while it waits, so other
`azure-deploy` runs queue behind it for up to about an hour.

**One-time step.** Remove the `image` key from `AZURE_TERRAFORM_VARS_JSON`. The
workflow writes that secret to `production.auto.tfvars.json`, which Terraform
loads after the pin and would silently override it. Every plan therefore fails
if the secret still sets an image different from the pin, and ignores one equal
to the pin with a warning. Do this before the first pin PR merges.

**What the guard accepts.** An empty plan finishes successfully without applying
(for example while `jobs_enabled=false`). Otherwise all of these must hold:

- every change is an in-place `update` of an `azurerm_container_app_job`; any
  create, delete or replace, and any other resource, is refused;
- every job in the plan is updated: all nine move together, because they share
  one SQLite state behind a lease and a partial bump could let an old image open
  a database that a newer one migrated;
- the only difference between each job's `before` and `after` is the container
  image, with nothing unknown until apply (a short allowlist covers the
  provider-computed `event_stream_endpoint` and `outbound_ip_addresses`);
- each job uses the tracked release tag or digest. Only an already enabled
  `digest-patreon` may advance from a paired `-club` tag to the same new version
  with that suffix. The paired image is published first. Enabling or removing
  the suffix requires the manual path.

`schedules_enabled`, `jobs_enabled`, environment values, crons and secrets
never change through this path, so schedule activation stays explicit.

**Then it waits and applies.** `release-apply` waits up to 20 minutes for the
planned images to exist in GHCR (the pin can merge before `release.yml` finishes),
signs in to Azure, and waits up to 45 minutes until no job has a Running or
Processing execution and no job's cron fires within the next five minutes (UTC).
An execution whose status cannot be read counts as busy. Only then does it run
`terraform apply` on the saved plan.

**On refusal** (or a timeout) the job fails and nothing is applied. Read the
verdict in the log, then use the manual path above: `operation=plan`, review,
`operation=apply`. A manual plan after a refused bump includes the image change
together with whatever the guard objected to. The first bump after cutover should be
compared with the guard by hand: Terraform may mark more provider-computed
attributes unknown on an update than the allowlist expects, in which case the
guard refuses safely and the allowlist needs extending.

**There is no human gate** between merging shipped code and production: the
checks are `ruff`, `pytest`, the repository's CI on the pin PR and the guard. To
stop a release, do not merge the code; to stop one that is tagged, close the
Renovate pin PR (or revert the pin on `main`, which deploys through the guard
again). Remember that a reverted pin only helps while the state schema is
unchanged, as below.

**Rollback and schema.** A pin is rolled back by a revert PR, which goes through
the same guard. Schema migrations are one-way, so that is only safe while the
newer image has not migrated the state. Once it has, recovery is a restore from the
daily backup (see [Interrupted runs and recovery](#interrupted-runs-and-recovery)),
not an image rollback.

## Codex login

Every model call is `codex exec` on the owner's ChatGPT subscription
([ADR 17](architecture/decisions/0017-summarize-with-codex-on-the-chatgpt-subscription-login.md)).
Codex has no long-lived subscription token: the login is a file, `auth.json`,
which the CLI rewrites whenever it refreshes its tokens. The jobs keep it as
one Key Vault secret, `digest-codex-auth` (`codex_auth_secret_name`):

1. A job that calls the model (every job except `relay` and `backup`) first
   takes the state lease and restores the state. Then `digest/cloud_run.py`
   reads the secret with the runner identity and writes it to `CODEX_HOME`
   (`/home/digest/.codex`).
2. The `codex` process receives `PATH`, `HOME` and `CODEX_HOME` and nothing
   else (`codex_subprocess_env`). No API key and no managed-identity endpoint
   can reach it, so a call cannot move to paid API billing. Terraform also
   rejects `OPENAI_API_KEY`, `CODEX_API_KEY` and `CODEX_ACCESS_TOKEN` in
   `secret_names`.
3. Before the job releases the lease, a changed `auth.json` is stored back as a
   new secret version, but only when the vault still holds the version the job
   restored.

The lease is what makes one login safe for seven jobs: only one of them runs at
a time, so two jobs never refresh the same login at once.

There is no fallback provider. What the log shows:

| Line | Meaning |
|---|---|
| `error_type=CodexLoginUnavailable failure_stage=codex_login` | The secret could not be read or is not a login file. The job still runs, so collection and state continue; its model calls fail and are reported as summarization failures. |
| `codex exec failed (auth)` | The login was restored but no longer works. Seed a new one. |
| `codex exec failed (usage_limit)` | The subscription's limit was hit. Nothing to fix; later runs retry. |
| `codex_login event=unchanged` | The login was restored and the CLI did not refresh it, so nothing was stored. The usual line. |
| `codex_login event=stored` | A refreshed login was saved. |
| `codex_login event=conflict` | A new login was seeded while the job ran. Yours is kept. |
| `error_type=CodexLoginNotStored failure_stage=codex_login` | A refreshed login was lost. The next job will most likely need a new one. |
| `codex usage: model=... input_tokens=... output_tokens=...` | One call's token counts. The subscription reports no cost. |

The login read and write errors emit `cloud_job event=failure`. An auth or
usage-limit error from the CLI can lead to a summarization failure. A job
killed by the platform timeout after
the CLI refreshed the login, and before the store, also loses that refresh.

This login is a credential for the whole ChatGPT account, not only for model
calls. It belongs to these jobs alone: never put the `auth.json` of another
machine or job in the vault, because whichever copy refreshes first invalidates
the other. Prompts carry collected Telegram and X text to OpenAI under the
account's ChatGPT terms, outside the EU; check the account's data controls
(model training off) before going live.

### Seed or replace the login

On a trusted machine, with a login nothing else uses:

```bash
export CODEX_HOME="$(mktemp -d)"
codex login --device-auth -c cli_auth_credentials_store=file
az keyvault secret set --vault-name DIGEST_VAULT --name digest-codex-auth \
  --file "$CODEX_HOME/auth.json" --content-type application/json --output none
rm -rf "$CODEX_HOME"; unset CODEX_HOME
```

Do this before the first Codex image runs, and again whenever a job reports
`codex exec failed (auth)`. Storing a new version while a job is running is
safe: that job keeps yours.

### Grant the runner write access to the login

The deployment identity may assign only Storage Blob Data Contributor and Key
Vault Secrets User
([Prepare configuration and deployment identity](#prepare-configuration-and-deployment-identity)).
The login needs Key Vault Secrets Officer on its one secret, which is not on
that list. A workflow apply that has to create
`azurerm_role_assignment.codex_auth` therefore stops on it with
`AuthorizationFailed` and changes nothing, because the jobs depend on it. Do
not widen the condition: the pipeline could then grant write access to vault
secrets.

Create the assignment once with the owner's login, through Terraform so that it
is recorded in state. This needs the same variables as the workflow, as a
private `infra/azure/production.auto.tfvars.json` (git ignores it), and a
private backend file with the four backend values plus `use_oidc = false` and
`use_cli = true`:

```bash
export TF_DATA_DIR="$(mktemp -d)" ARM_USE_CLI=true
export ARM_SUBSCRIPTION_ID=YOUR_SUBSCRIPTION_ID
terraform -chdir=infra/azure init -input=false -backend-config=/PRIVATE/backend.hcl
terraform -chdir=infra/azure plan -target=azurerm_role_assignment.codex_auth \
  -out=/PRIVATE/role.tfplan
# Go on only if it says: Plan: 1 to add, 0 to change, 0 to destroy.
terraform -chdir=infra/azure apply /PRIVATE/role.tfplan
rm -rf "$TF_DATA_DIR" /PRIVATE/role.tfplan; unset TF_DATA_DIR
```

`TF_DATA_DIR` keeps this backend setting out of `infra/azure/.terraform`. The
plan file is sensitive; delete it. Afterwards the workflow's plan no longer
lists the assignment. This was done for production on 2026-12-04, after a
workflow apply had been refused. A rebuilt environment needs it again before
its first apply with `jobs_enabled`.

### Moving from the Claude CLI

1. Seed the login as above.
2. Merge the change. The release builds and Renovate's image bump merges on its
   own. Its plan fails validation while the variables still have the old shape,
   so nothing deploys and the old image keeps running.
3. Update `AZURE_TERRAFORM_VARS_JSON` (or the local tfvars) to match
   [production.auto.tfvars.example](../infra/azure/production.auto.tfvars.example):
   `ANTHROPIC_MODEL`, `CLAUDE_TIMEOUT_SECONDS` and `CLAUDE_EFFORT` become
   `CODEX_MODEL`, `CODEX_TIMEOUT_SECONDS` and `CODEX_EFFORT`; every model value
   becomes a `gpt-...` id; `FALLBACK_*`, `ANTHROPIC_FEDERATION_*`,
   `ANTHROPIC_WORKSPACE_ID`, `CLAUDE_CONFIG_DIR` and `DISABLE_AUTOUPDATER` go;
   `CLAUDE_CODE_OAUTH_TOKEN` leaves `secret_names`.
4. Create the runner's role on the login by hand
   ([above](#grant-the-runner-write-access-to-the-login)), then run the manual
   plan/apply once. That plan carries the new image and the login settings for
   all nine jobs, so it is not image-only and the release guard would refuse
   it. Image and settings change together.
5. Watch one `daytime` and one `daily` execution: a delivered digest, a
   `codex usage` line, and `codex_login event=unchanged` or `event=stored`. A
   run with nothing to summarize logs the login line without a usage line; a
   job that never calls the model, such as `relay`, logs neither.
   To roll back, revert the merge (Terraform now rejects the old settings),
   restore the previous variables and image pin, and apply by hand. The Claude
   token stays in the vault until the next step, so that works.
6. Once Codex has run cleanly for a week, remove what Claude needed: the vault
   secret `digest-claude-oauth-token`, the Claude subscription token itself,
   the Anthropic federation rule and service account, and the Entra app
   `claude-api-federation`. These are deletions and a token revocation; do them
   by hand and deliberately.

## State handoff and activation

This procedure was carried out for the 2026-10-08 cutover. It stays as the
record of what was done and as the template for any later handoff or rebuild;
read its future tense accordingly.

Complete shared homelab alert separation first: jobs-refresh currently uses
`DIGEST_NOTIFY_*` credentials independently of the digest application. Retain
the legacy secret scope until the generic myapps alerts are deployed and tested.
Do not revoke shared Docker/GHCR credentials or remove VM backup machinery.

Pause all nine VM timers: `digest`, `digest-overnight`, `digest-evening`,
`digest-daily`, `digest-weekly`, `digest-positions`, `digest-patreon`,
`digest-relay`, and `digest-backup`. Drain their matching services and Docker
one-shots, including the backup writer. Confirm no digest process or Telegram
session remains. Never run the same Telegram StringSession in the VM and cloud
at once, including a supposedly isolated pilot. Hiding delivery channels marks
them resolved and is not a dry-run switch.

Before any migration image or ordinary release initializes the VM database,
create and retain a consistent SQLite online-backup snapshot of the source
schema and record its `PRAGMA user_version`. The migration adds schema v8:
`0.28.0` must never open a database after that upgrade. This is a preservation
and diagnosis artifact, not a return-to-VM procedure. Keep the VM on its current
image until it is drained.

After draining, create a consistent SQLite online-backup snapshot and transfer
the database, live X cookie file and archives through the explicit state
bootstrap procedure. Protect the staging directory (mode 0700, files 0600).
Verify checksum/integrity, table counts, source cursors, latest digest IDs,
delivery flags and archive lineage before the cloud manifest becomes canonical.
Preserve the latest `x-cookies.json.live`: an original Key Vault cookie seed
must not overwrite a rotated cookie from the transferred bundle. Do not set
`X_COOKIES` alongside `X_COOKIES_PATH` in the Azure runtime.

Operator bootstrap/export/reconciliation/cookie commands create private temporary
working directories and remove them after SQLite connections close, watchdogs
stop and leases are released.
They do not touch the configured persistent `DIGEST_CLOUD_DATA_DIR`. Explicit
export destinations remain private durable output and must be removed by the
operator after verification. Use explicit Azure CLI authentication; grant the
operator Blob Data Contributor on this
container through the established administrative process. Do not grant broader
vault access to run an export. The application reads all cloud configuration
through `CloudConfig`:

```sh
export DIGEST_CLOUD_ACCOUNT_URL=https://YOUR_ACCOUNT.blob.core.windows.net
export DIGEST_CLOUD_CONTAINER=digest-state
export DIGEST_CLOUD_NAMESPACE=production
uv run python -m digest.cloud_state --operator-login bootstrap /PRIVATE/FINAL_STATE_DIR
uv run python -m digest.cloud_state --operator-login export /PRIVATE/VERIFY_EXPORT_DIR
```

Source contains `state.db`, `archive/`, and the existing `x-cookies.json` seed
and/or rotated `x-cookies.json.live`. Preserve their names and modification
times: the collector chooses the current jar using this ordering. Bootstrap
refuses a namespace with an existing manifest.
Exports require an empty private destination and contain `bundle.tar.gz` plus
`manifest.json`; preserve them together. Verify hashes and SQLite integrity and
row/cursor/delivery parity without printing credential or message contents.


Run manual probes with test inputs/destinations before activating production.
The ordinary cloud runner retains its schedule-slot checks when started
manually: use a valid current slot or an explicit reviewed catch-up slot. Run
job commands through Azure job execution overrides on the migration image;
`cloud_run` uses managed identity and is not an operator-login workstation CLI.
The runtime command is `python -m digest.cloud_run JOB`, where `JOB` is one of
`daytime`, `overnight`, `evening`, `daily`, `weekly`, `positions`, `patreon`,
`relay`, `backup`. Each production execution acquires the same renewable state
lease, validates the current bundle, checkpoints progress and fails closed on
absent/corrupt state or lost ownership. Test subscription authentication,
collectors, publication and cloud-only export/restore into a separate namespace.

### Egress go/no-go gate

Record cloud execution IDs, image/configuration pins and status-only evidence
for **every enabled collector and publication lane**: Telegram/relay, X, RSS,
Hacker News, Polymarket, Patreon and positions as configured. Verify
subscription Codex calls, HU translation, daily web verification, the Codex
login round trip (restore, and a stored refresh once one has occurred),
Telegram notifications, site ingest and
email only if enabled. A TCP connection or one successful digest is insufficient:
validate authenticated requests and actual parsing/publication, including paid
Patreon access. An empty healthy feed can pass with authenticated/status evidence;
an auth or blocked-egress failure cannot pass merely because other sources work.
Do not print session headers, cookie values or collected bodies in the evidence.

**Go:** representative manual cloud runs exercise every enabled path without
persistent 401/403, challenge pages, IP/region denial or rate-limit failure, output
quality matches the baseline, and alerts plus cloud restore are demonstrated.
Run session-bearing checks only after VM writers are drained, or use separate
test sessions and a separate pilot namespace. Never reuse the production
Telegram session concurrently. Production credentials need their own final
post-drain verification before schedule activation.

**No-go:** any enabled source loses access from Azure, subscription authentication
fails, publication is uncertain, or the representative tests are incomplete.
Keep schedules disabled and preserve state; do not resume execution on the VM.
Investigate and repeat controlled tests. NAT Gateway/static egress or a proxy is
a separate reviewed cost/security decision and cannot be assumed to fix a
provider's data-center block. Disabling a collector requires the owner's explicit
approval of the quality loss. Record actual outbound transfer, Blob operations,
retained bytes and execution minutes before accepting the monthly estimate.

After state handoff succeeds, set `schedules_enabled=true` through a reviewed
plan/apply. **Manual-to-Scheduled changes replace job resources in AzureRM**;
the protected storage account/container remain. Do not change trigger types
while executions are running. All cron is UTC. Daily/weekly have two UTC
candidates and validate Budapest local time before storage/model work, with a
ten-minute startup grace. Wrong-DST candidates are inexpensive no-ops.

| Job | UTC schedule | Delivery behavior |
|---|---|---|
| daytime | `0 6,12 * * *` | Window; ordinary channels |
| overnight | `0 0 * * *` | Window; hide Telegram |
| evening | `0 18 * * *` | Window; hide Telegram and site |
| daily | `30 18,19 * * *` | 20:30 Europe/Budapest |
| weekly | `45 19,20 * * 0` | Sunday 21:45 Europe/Budapest |
| positions | `25 1,5,9,13,17,21 * * *` | Existing tracked-project lane |
| patreon | `50 * * * *` | Existing per-post lane |
| relay | `40 * * * *` | Verbatim forwarding, deterministic MTProto IDs |
| backup | `15 4 * * *` | Snapshot/retention |

After a successful handoff, deploy all six homelab enable flags false (master,
daily, weekly, positions, Patreon and relay). The master alone does not stop
independent modes. Observe seven days including a weekly digest, validate every
mode, auth, cookie rotation, output quality, alerts and cloud restore, then
retire digest-specific homelab definitions. Physical deletion of source state
and credentials is a separate reviewed cleanup. The shared VM remains for its
other applications. Recovery takes place within Azure.

## Credential rotation after cutover

After cutover the dedicated digest vault is authoritative for env credentials;
updating `kv-homelab-prod-th` or running homelab Ansible does not update Azure jobs.
Temporarily grant the operator Secrets Officer on the digest vault through the
scoped grant/revoke procedure above. Pause and drain affected jobs, review the
existing secret's metadata without its value, then capture the newly authorized
credential in a private 0600 file under a 0700 directory. Avoid `--value`, shell
history, command substitution and raw secret output.

For Telegram, run `uv run python scripts/telegram_login.py` interactively on the
operator's machine. The helper intentionally displays the new session for the
owner; do not capture its terminal output in logs. Paste the session with a hidden
prompt into the private file, then use `az keyvault secret set --vault-name
YOUR_DIGEST_VAULT --name digest-tg-session --file /PRIVATE/telegram-session.txt
--tags envvar=DIGEST_TG_SESSION folder=digest file-encoding=utf-8 --output none`.
Preserve any additional tags, non-null content type, expiry and not-before from
the metadata preflight through the corresponding CLI flags; those attributes
are per version and must not be silently reset. Verify latest version metadata,
wait for job secret-reference refresh, and prove the next Manual run authenticates
with the new version before reactivating schedules. If refresh fails, use the
reviewed Azure job replacement path while jobs are drained. Preserve delivery
and cursor state. Remove the temporary role, verify lost access and erase the
private input after successful validation. Patreon/OAuth rotations follow
the same dedicated-vault procedure using their exact manifest names/tags.

#### Reddit retired

Reddit was retired as a source on 2026-10-23
([ADR 12](architecture/decisions/0012-retire-reddit-collection.md)). There is no
Reddit credential, proxy or schedule input left to rotate or operate. Do not
re-enable it by restoring a cookie or a proxy.

Teardown, in order, after the code-removal change has merged and been released:

1. Through the azure-deploy plan and apply, remove every `REDDIT_*` key from
   production `app_env` (`REDDIT_ENABLED`, `REDDIT_API_BASE` and the rest) and
   the Reddit entries from `secret_names`. Confirm the plan changes only those
   settings on the jobs.
2. Delete the digest Key Vault secrets `digest-reddit-session`,
   `digest-reddit-proxy-key`, `digest-reddit-access-client-id` and
   `digest-reddit-access-client-secret`. Delete `edge-reddit-proxy-key` in the
   homelab vault.
3. Delete the `reddit-proxy` Cloudflare Worker with `wrangler delete` (code is
   removed from `toom-edge`).
4. In Cloudflare: remove the `reddit-proxy` tunnel route, its dedicated Access
   application and the `digest-reddit` service token. The `reddit-proxy` Compose
   service in `toom-macmini-homelab` is removed in that repository.

Items already collected with source `reddit` stay in the state database and on the
published site; nothing deletes them.

### Rotate the cloud X cookie jar

X has no secret in the dedicated vault: its current jar is in leased runtime
state. Extract `auth_token` and `ct0` from a fresh dedicated browser session using
the README procedure. Save the JSON privately (0700 directory, 0600 regular file;
no symlink), pause/drain cloud jobs, configure the production Blob namespace and
a writable private directory for the verification export, then run:

```sh
uv run python -m digest.cloud_cookies /PRIVATE/cookies.json --operator-login
uv run python -m digest.cloud_state --operator-login export /PRIVATE/COOKIE_VERIFY
```

The command uses a temporary private working copy, Azure CLI authentication
and scoped runtime-container Blob access, acquires the same renewable lease and
watchdog, validates current state and
the JSON, updates both seed/live cookie files, and commits a guarded canonical
checkpoint without contacting X or changing database records. Inspect exported
file hashes/mtime and database parity without printing cookies; then test one
Manual X-enabled run and require successful collection before resuming schedules.
Delete the private JSON/export after verification. Lost ownership or an ambiguous
Blob commit fails closed: inspect/export the canonical generation before deciding
whether to repeat the operation. Never seed an empty cloud database or replace a
newer live jar with the historical homelab vault seed.

## State formats and rollout

Runtime state is a sequence of immutable generations behind one mutable
`manifest.json` (the lease and etag live on it). Two generation formats exist.
This release reads both, always; `DIGEST_CLOUD_STATE_FORMAT` only decides what
**new** checkpoints write. It is read in `CloudConfig` and used by the jobs
(`cloud_run`) and the operator commands (`cloud_state`, `cloud_cookies`,
`cloud_reconcile`).

| `DIGEST_CLOUD_STATE_FORMAT` | New checkpoints write | Blobs |
|---|---|---|
| `bundle` (default) | One gzip bundle per checkpoint: `state.db`, cookies and archive | `bundles/<uuid>.tar.gz` |
| `objects` | An immutable index per checkpoint plus the chunks it needs | `snapshots/<uuid>.json`, `objects/<sha256>` |

The decision and the alternatives that were rejected are in
[ADR 14](architecture/decisions/0014-checkpoint-changed-chunks-instead-of-full-bundles.md).

### Objects layout

- The index lists two streams: the SQLite `backup()` snapshot (`state.db`) and
  a deterministic uncompressed tar of the cookie jars and the archive
  (`aux.tar`: sorted members, fixed ownership and mode, exact mtimes). Two
  streams keep archive changes from shifting the database's chunk boundaries.
- Each stream is cut into fixed 1 MiB chunks. A chunk is stored once as
  `objects/<sha256 of the raw chunk>`, zlib-compressed.
- Only chunks not listed by a currently published generation are uploaded. An
  existing object (HTTP 409) is accepted only after it is downloaded and its
  content hash verified; accepting it changes its etag. An existing object
  with the wrong content is deleted and rewritten from the local bytes under
  the lease (logged as a warning; soft delete keeps the bad copy).
- A checkpoint refuses state larger than the export limit (512 MiB).
- The manifest is schema 1 while every reference is a legacy bundle, and
  schema 2 (each reference typed `kind: bundle|snapshot`) as soon as any
  reference is a snapshot. Retention is unchanged: current, previous and up to
  seven dailies.
- Restore reads the index, downloads the chunks in parallel (8 workers),
  verifies each chunk and both streams by hash, runs SQLite `quick_check`,
  extracts the aux tar with the same allow-list as a bundle, then replaces the
  local files. Any mismatch fails closed.
- Per-checkpoint cleanup deletes only dropped legacy bundles and snapshot index
  blobs. Chunk objects are removed only by the daily prune in the backup job,
  which keeps every object any retained generation's index lists and deletes
  nothing if any referenced index cannot be read. Its deletes are conditional
  on the listed etag, so an object reused since the listing is kept.
- Operator export, the daily backup copy and `bootstrap_export` are unchanged
  in format: see [Independent daily backup account](#independent-daily-backup-account).

### Rollout and rollback

1. Deploy this release with the default (`bundle`). Nothing changes in what is
   written.
2. A separate infrastructure change sets `DIGEST_CLOUD_STATE_FORMAT=objects`
   on the jobs. It is not an image change, so it goes through the manual
   `azure-deploy` plan/apply, not the image-pin fast path. Production has set
   it in `cloud_env` of `infra/azure/main.tf` since 2026-11-26, so `app_env`
   cannot override it.
3. Rollback of the setting: set it back to `bundle`. The release still reads
   every snapshot, and the manifest returns to schema 1 once no reference is a
   snapshot any more: after the last snapshot daily ages out, up to seven days.

**Image rollback limit.** An image older than this release cannot read a
schema-2 manifest and fails closed with "Unsupported state manifest". Once
`objects` has written a snapshot, do not roll the image back past this release
without first returning to a bundle-only manifest (step 3, then wait up to seven
days). The exported backups stay in the legacy format, so a restore from the
backup account (below) works with an older image.

**Verifying the switch.** None of these needs a data-plane role on the state
account:

1. The plan changes only the jobs, in place, adding this one variable. Any
   replace, or any other resource, means stop.
2. The next executions of every job succeed. Restore and checkpoint fail
   closed, so a success means the snapshot was written, published and read
   back by the following run.
3. The console logs show no `failed verification` warning and no
   `event=failure`.
4. The next 04:15 `backup` succeeds. It is the first run that reassembles a
   snapshot into the exported bundle, copies it and prunes chunk objects.
5. Over the next days the state account's daily `Ingress` metric falls from
   about 4.6 GB towards 0.2 GB and `UsedCapacity` falls as the deleted bundles
   leave soft delete (3 days). Transactions rise; that is expected.

## Interrupted runs and recovery

Platform retries are disabled. A job waits at most ten minutes for the shared
lease. Cursor jobs (`daytime`, `overnight`, `evening`, `positions`, `patreon`,
`relay`) skip with a structured log and successful exit when startup is more
than ten minutes late or contention exhausts the wait; the next cursor run can
collect missed input. Investigate repeated skips and check coverage against the
Grafana schedule rules in [the cutover procedure](#move-job-alerts-to-grafana).
Daily, weekly and backup remain hard failures for these conditions and require
an explicit catch-up slot.

Lease acquisition, idempotent Blob reads and immutable bundle, index and chunk
uploads allow three total attempts with 0.5/1-second backoff. Bundle and index
upload retries use fresh names: a lost acknowledgement can leave an orphan for
guarded garbage collection. A chunk object is content-addressed, so its retry
reuses the name and an existing object (HTTP 409) is accepted only after its
content hash is downloaded and verified; one with the wrong content is
rewritten under the lease.
Transient lease renewals retry with 0.5/1/2-second capped backoff while the original
proven lease has more than the safety margin remaining. They never extend the
known deadline without a successful renewal response. The independent
watchdog still fences the process before ownership expires. Manifest commits and
external delivery are never blindly retried; ambiguous writes fail closed.
A missed daily or weekly synthesis requires an explicit catch-up slot. For example, after
reviewing the missed summer daily slot:

```sh
python -m digest.cloud_run daily --catch-up-slot 2026-10-08T18:30:00+00:00
```

The slot must match the schedule, be in the past and not already completed.
Run with the same configured Azure identity/namespace and image; do not launch
an unguarded `python -m digest` process against production cloud state.

For a failed window summarization, first inspect a validated copy of the latest
persisted bundle. Check `cloud_completed_slots`, unclaimed `items` (`digest_id IS
NULL`), the relevant `digests` and their per-channel flags, and
`cloud_delivery_intents`. Collection commits items and cursors before synthesis;
a failed summary leaves those items unclaimed and the slot incomplete. A later
window may already have claimed and delivered them. Do not reset cursors, delete
digests or replay an already delivered backlog. Reconcile `inflight` or
`uncertain` Telegram delivery against the destination before any resend.

After reviewing the state and deploying the fix, a daytime catch-up uses an Azure
job execution override with the same configured identity and namespace:

```sh
python -m digest.cloud_run daytime --catch-up-slot 2026-10-10T12:00:00+00:00
```

This processes the current unclaimed backlog and newly collected items, subject
to the normal selection limits; it does not reconstruct an exact historical
window. Verify a successful execution, persisted slot completion, channel flags
and the actual destinations. Repeating a completed slot skips work. An alert
automatically resolving only means its rolling query condition cleared; it does
not prove the missed digest was recovered.

Telegram sending and Blob checkpoints cannot commit atomically. An uncertain
send blocks automatic resend for that channel. Inspect the destination and
decide whether the digest was received. Record the confirmed outcome under the
lease, or reset to pending only after establishing that no message was sent:

```sh
uv run python -m digest.cloud_reconcile DIGEST_ID telegram confirmed --operator-login
uv run python -m digest.cloud_reconcile DIGEST_ID telegram pending --operator-login
```

Use one decision, not both. Reconciliation updates state without publishing.
Then use the guarded runner to finish pending safe channels. Site publication
reuses the digest ID; relay retries preserve deterministic MTProto `random_id`.
Never blindly resend an unknown Telegram outcome.

For corrupt state or a bad cloud release, disable/drain cloud jobs, preserve
the failed generation for diagnosis, restore a validated compatible cloud
backup and cookie/archive bundle, verify lineage and resume the cloud jobs.
Restore into a fresh namespace, then point the reviewed Azure configuration at
it; never overwrite the damaged canonical manifest without retaining evidence.
For a rehearsal, leave production unchanged and compare a second export:

```sh
# Export current state, or choose one retained daily backup explicitly.
uv run python -m digest.cloud_state --operator-login export /PRIVATE/RESTORE_SOURCE --backup-date YYYY-MM-DD
export DIGEST_CLOUD_NAMESPACE=restore-test
uv run python -m digest.cloud_state --operator-login bootstrap /PRIVATE/RESTORE_SOURCE
uv run python -m digest.cloud_state --operator-login export /PRIVATE/RESTORE_VERIFY
```

Verify bundle/database/cookie hashes and row counts. For actual recovery, choose
a new recovery namespace instead of `restore-test`, update Terraform `namespace`
while jobs are drained, review/apply and resume only after lineage verification.
Revert the image pin (see [Image upgrades](#image-upgrades)) if a compatible
prior cloud image is required; preserve uncertain-delivery
records across recovery. Restoring an older backup can replay confirmed sends
that happened after that snapshot: reconcile destination history and affected
cursors/delivery intent before resuming publication.

Do not create an empty database to make startup succeed. Test export/restore
into a separate namespace before calling backup complete. Seven daily backups
and 365 days of archives are distinct from 90-day item pruning. Checkpoint
garbage collection must protect the current manifest and retained backups, and
every chunk object any retained snapshot index lists;
ordinary age-only Blob lifecycle deletion is unsafe for referenced objects.

### Independent daily backup account

The backup job must copy a validated `bundle.tar.gz` and `manifest.json` to the
separate private `digest-backups` container/account before its slot can complete.
It checkpoints, copies, and only then prunes the runtime account, so a prune
failure never prevents the independent copy.
The format of this copy does not depend on `DIGEST_CLOUD_STATE_FORMAT`: for a
snapshot generation the export reassembles the same self-contained bundle (the
exported manifest's `bundle` describes the produced file and carries a `source`
reference), so `bootstrap_export` and the restore steps below are unchanged.
It uploads the bundle first, verifies its stored size and SHA-256 by streaming
readback, then uploads and verifies the manifest as the completion marker.
Transient storage failures allow up to three attempts with 0.5/1-second
backoff inside the existing lease safety margin. Each copy retry uses a fresh
prefix; an ambiguous partial copy is not recorded as a successful backup and
may leave an orphan for retention cleanup. SDK automatic retries stay disabled
because the guarded
outer loop owns these budgets. Authentication, missing state, integrity errors
and lease loss fail immediately. A final failed copy fails the backup job.
Retained references in the runtime account are useful local
history but are not an independent account backup.

`DIGEST_CLOUD_BACKUP_ACCOUNT_URL`, `DIGEST_CLOUD_BACKUP_CONTAINER` and
`DIGEST_CLOUD_BACKUP_IDENTITY_CLIENT_ID` are configured on the backup job only.
The distinct backup-writer identity can write that container; ordinary runner
and runtime pruning cannot access it. Blob versioning and 14-day soft deletion
protect logical deletion; lifecycle retains independent copies/old versions for
30 days under the backup prefix, with deleted versions retained for up to
14 additional days by soft deletion and billed accordingly. The runtime account
retains seven daily
referenced generations separately. This is not immutable storage: the backup
writer can delete copies, and both accounts share subscription/region and
administrative authority. Cross-subscription/provider or immutable retention is
a future requirement decision, not claimed protection.

For restore, grant a recovery operator temporary **Storage Blob Data Reader**
on the backup container, select an explicitly completed prefix from the backup
record (manifest must exist), and download only its bundle/manifest into an empty
0700 directory with 0600 files. Verify the manifest hash, SQLite integrity and
lineage, then use the existing `digest.cloud_state --operator-login bootstrap
/PRIVATE/RESTORE_SOURCE` into a fresh runtime namespace. Reconcile delivery
history after older restores. For the selected complete prefix, the downloads are:

```sh
umask 077
mkdir -m 700 /PRIVATE/RESTORE_SOURCE
export DIGEST_BACKUP_ACCOUNT=YOUR_BACKUP_ACCOUNT
export DIGEST_BACKUP_PREFIX=backups/production/YYYY-MM-DD/COMPLETE_COPY_UUID
az storage blob download --auth-mode login --account-name "$DIGEST_BACKUP_ACCOUNT" \
  --container-name digest-backups --name "$DIGEST_BACKUP_PREFIX/bundle.tar.gz" \
  --file /PRIVATE/RESTORE_SOURCE/bundle.tar.gz --output none
az storage blob download --auth-mode login --account-name "$DIGEST_BACKUP_ACCOUNT" \
  --container-name digest-backups --name "$DIGEST_BACKUP_PREFIX/manifest.json" \
  --file /PRIVATE/RESTORE_SOURCE/manifest.json --output none
chmod 600 /PRIVATE/RESTORE_SOURCE/bundle.tar.gz /PRIVATE/RESTORE_SOURCE/manifest.json
```

Keep the two files from one prefix together; do not mix dates or generations.
Revoke only the recovery assignment this procedure created and verify access
after propagation. Pilot acceptance requires a restore
from this **separate account**, not merely a second namespace in runtime storage.

## Alerts, cost and residency

### Move job alerts to Grafana

Azure Log Analytics continues to ingest the Container Apps console and system
logs in West Europe. Grafana on the Mac mini evaluates job alerts from those
logs. The cutover also disables the 80% and 100% Azure budget emails while
keeping the budget available in Azure Cost Management.

Before removing the Azure Monitor rule, verify Grafana can query real
production rows for every job and can route firing and recovery notifications
to the intended contact. Cover these signals:

- Application failures from `cloud_job event=failure`, grouped by logical job
  and `failure_stage`. Include Codex login, summarization, delivery and the
  `backup_stale` event (reported by `daytime` after 26 hours).
- Uncertain delivery from `cloud delivery uncertain`. Check the destination and
  durable slot state before any replay.
- Azure platform failures from system events of type `Error` or reasons
  `ContainerCrashing`, `ErrImagePull`, `ImagePullBackOff` or
  `JobExecutionFailed`. Verify the actual workspace schema and use the job
  resource name when a line has no `job=` field.
- Missing scheduled work, measured against each job's UTC cron and execution
  grace period. A lease-contention or late-start skip is a diagnostic signal.
  A completed slot can be reported again as `already_completed`, so use the
  slot identifier and distinguish completed work from skipped or `not_due`
  events. Route datasource errors separately from a quiet result in a failure
  query.

Use a historical failure and a controlled notification test to confirm job
labels, routing and timing without breaking a production job. Confirm clean
runs stay quiet, ingestion still works and Grafana evaluates on schedule.
Keep Azure failure notifications active until these checks pass. The Log
Analytics daily quota can drop logs, and the Mac mini must be up to evaluate
rules and send notifications.

Then review a saved plan privately with the existing remote backend. For this
change the planned actions should be deleting
`azurerm_monitor_scheduled_query_rules_alert_v2.digest["failures"]` and
`azurerm_monitor_action_group.owner`, and updating
`azurerm_consumption_budget_resource_group.digest` in place to disable both
notification thresholds. Reject a plan with unrelated changes. This public
repository's deployment workflow prints and uploads raw plan data. Review
the plan in a private operator session because the prior action group state
contains the recipient address.
Apply the reviewed plan after explicit approval and verify the Azure rule and
action group are gone, Grafana still evaluates the job rules, and the jobs,
log ingestion and Azure budget remain in place with both notifications
disabled. The existing email input stays in the disabled notification blocks.
If Grafana coverage fails after the cutover, restore the previous Terraform
configuration and review a new plan before applying it.

The pre-migration estimate was approximately $1–2/month including alerts with
available Container Apps grants; reserve $5 for a pilot. Durability checkpoints
skip uploads when the database/cookie/archive content is
unchanged. In the default `bundle` format they use fast gzip compression;
unchanged checkpoints still snapshot, compress and hash locally, and fast
compression trades CPU for larger stored bytes, and a changed checkpoint uploads
the full bundle (about 32 MB each in the November 2026 measurement: 144 uploads,
about 4.6 GB a day). With `DIGEST_CLOUD_STATE_FORMAT=objects` a changed
checkpoint uploads only the changed 1 MiB chunks plus a small index (measured
over 30 checkpoint pairs: 0.74 MB median, 1.48 MB mean, 20 MB at the evening
digest, instead of 32.4 MB each), at the price of more blob operations; the
effect on the bill has not been measured. **Real storage and
execution cost has not been measured** after either format. Blob soft
deletion retains removed runtime objects for 3 extra days (cut from 14 on
2026-11-26, when deleted bundles reached about 60 GB); reference-aware pruning
and seven daily backups bound
ordinary live history. Recalculate transfers, writes, retained bytes, boot time
and logs after the pilot. The monthly budget defaults to 5 **billing-currency
units** for the **app resource group only** and tracks spending in Cost
Management with the 80% and 100% email notifications disabled. The separate
backup and backend groups are outside that budget.
Reconcile all three groups, including vault operations and backup versions, when
measuring total monthly hosting cost. Subscription fees
remain separate. Dedicated-vault, backup-account and backend-storage costs belong in actual
spending reconciliation.

Runtime blobs, independent backup blobs, Terraform backend blobs, the dedicated
vault and 30-day logs
stay in West Europe. The source homelab vault remains in Germany West Central;
copying digest credentials moves their Azure storage within the EU. This does
not establish GDPR compliance or change external providers' processing terms.
Azure managed identity, Container Apps definitions and Blob SDK/leases create
Azure coupling; SQLite and release containers remain
portable. Telegram, X, OpenAI and the existing Cloudflare site retain their
external processing/residency characteristics. Avoid publishing message bodies,
session/cookie contents, credential-bearing URLs or model inputs in logs.

Reference contracts: [Container Apps Jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs),
[AzureRM job resource](https://registry.terraform.io/providers/hashicorp/azurerm/5.4.0/docs/resources/container_app_job),
[Blob leases](https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-lease),
[Key Vault job secrets](https://learn.microsoft.com/en-us/azure/container-apps/manage-secrets),
[Azure budgets](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/tutorial-acm-create-budgets),
[Azure Terraform backend](https://developer.hashicorp.com/terraform/language/backend/azurerm),
[Blob versioning](https://learn.microsoft.com/en-us/azure/storage/blobs/versioning-overview).

## Club preflight

Prepare the [separate receiver](../workers/club-inbound/README.md) first.
Use a release with a matching `-club` image. Set the private `azure-plan`
environment secret `AZURE_CLUB_TRIGGER_URL` to the deployed HTTPS origin.
This selects the existing vault secret named `digest-club-trigger-token`
without replacing the private Terraform variables. For a different vault
secret name use the `club_trigger` object from
[the example](../infra/azure/production.auto.tfvars.example) instead.
The workflow rejects configuring both. The token stays outside Actions and
Terraform. Only the Patreon job receives the marker environment variables.
All jobs share a runner identity with access to the vault.

Use the reviewed manual plan/apply workflow. Check that the job keeps
its existing schedule, CPU, memory and Patreon configuration. The paired
image and two marker settings should be the only changes to the job.
Terraform rejects shared `CLUB_*` variables. Do not configure `CLUB_AFTER_URL`
during staging. Normal runs continue to process Patreon without polling.

For a separately approved [one-time execution override](https://learn.microsoft.com/en-us/azure/container-apps/jobs#override-job-configuration),
use a private YAML file with the exact deployed Club image and marker origin.
Only include these two environment entries. The template below runs a GET
without entering the delivery path.

```yaml
containers:
  - name: digest
    image: ghcr.io/dezoxy/notification-digest:REPLACE_VERSION-club
    resources: {cpu: 0.5, memory: 1Gi}
    command: ["python", "-m", "digest.club_check"]
    args: ["--pending"]
    env:
      - name: CLUB_TRIGGER_URL
        value: https://club-trigger.example.com
      - name: CLUB_TRIGGER_TOKEN
        secretRef: club-trigger-token
```

```sh
az containerapp job start --subscription "$AZURE_SUBSCRIPTION_ID" \
  --resource-group "$RESOURCE_GROUP" --name digest-patreon --yaml "$PRIVATE_TEMPLATE"
```

Verify the execution log reports the marker status. For a separate synthetic
browser run, use `args: ["--smoke"]` and omit the env block. Neither check
exercises member access. If staging needs to be rolled back, remove
`AZURE_CLUB_TRIGGER_URL` or the explicit `club_trigger` object and review the reverse manual plan. Roll back to the standard
image before pinning any release that lacks the paired tag.

### Member access and cutover

1. Confirm authorization for automated collection and external processing.
   Provision `digest-club-email` and `digest-club-password` in the digest
   vault. Never put credentials into workflow settings or template files.
2. With the marker configured, set the `azure-plan` environment secret
   `AZURE_CLUB_LOGIN_ENABLED` to `true`. Review the plan before applying.
   Only `digest-patreon` should gain login references. It still uses Patreon.
3. For an approved read-only check use the one-execution template above,
   replace the arguments with `["--member"]` and replace the env list with
   `CLUB_LOGIN_EMAIL` and `CLUB_LOGIN_PASSWORD` using `secretRef` names
   `club-login-email` and `club-login-password`. Inspect the count-only
   output. A challenge or an empty article blocks the cutover. This browser
   has no saved session and expects a normal email and password flow.
4. Match the last delivered post to the first page of Club articles and
   store its canonical URL in vault secret `digest-club-after-url`.
   Set `AZURE_CLUB_CUTOVER_ENABLED` to `true` only after a successful check.
   Review a fresh plan. It should replace the two Patreon source settings
   with the checkpoint reference only on the Patreon job. Keep the existing
   schedule and state. After applying, rerun the member check including
   `CLUB_AFTER_URL` via `club-after-url` and verify the scheduled execution.
5. For rollback, set the cutover flag to `false` and review the plan to
   restore the old settings. Check the old source is still available.
   Disable login before removing the marker configuration. Neither rollback
   nor changing the initial URL clears a committed Club cursor.
