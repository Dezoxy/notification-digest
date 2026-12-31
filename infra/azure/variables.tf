variable "resource_group_name" {
  type    = string
  default = "notification-digest-westeurope"
}

variable "location" {
  type    = string
  default = "westeurope"
  validation {
    condition     = var.location == "westeurope"
    error_message = "This reviewed migration targets West Europe. Review residency and pricing before changing region."
  }
}

variable "storage_account_name" {
  description = "Globally unique, lowercase alphanumeric name; set during deployment preparation."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9]{3,24}$", var.storage_account_name))
    error_message = "Storage account names require 3-24 lowercase letters/digits."
  }
}

variable "backup_resource_group_name" {
  description = "Separate resource group for recovery copies outside the runtime account."
  type        = string
  default     = "notification-digest-backups-westeurope"
  validation {
    condition     = lower(var.backup_resource_group_name) != lower(var.resource_group_name)
    error_message = "Recovery copies require a separate resource group from the runtime."
  }
}

variable "backup_storage_account_name" {
  description = "Globally unique recovery storage name, different from the runtime account."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9]{3,24}$", var.backup_storage_account_name))
    error_message = "Backup storage names require 3-24 lowercase letters/digits."
  }
  validation {
    condition     = var.backup_storage_account_name != var.storage_account_name
    error_message = "Recovery copies must use a different account from runtime state."
  }
}

variable "image" {
  description = "Exact GHCR release tag or digest, pinned in the tracked image.auto.tfvars.json. The default is the VM baseline, which has no cloud runner."
  type        = string
  default     = "ghcr.io/dezoxy/notification-digest:0.28.0"
  validation {
    condition     = can(regex("^ghcr\\.io/dezoxy/notification-digest(:[0-9]+\\.[0-9]+\\.[0-9]+|@sha256:[0-9a-f]{64})$", var.image))
    error_message = "Use an exact release version or sha256 digest; floating tags are forbidden."
  }
}

variable "club_trigger" {
  description = "Optional HTTPS marker origin and dedicated digest vault secret name for the Patreon job. Enabling or disabling requires a manual apply."
  type = object({
    url               = string
    token_secret_name = string
  })
  default = null
  validation {
    condition = var.club_trigger == null ? true : (
      length(var.club_trigger.url) <= 261 &&
      can(regex("^https://([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$", var.club_trigger.url))
    )
    error_message = "The Club trigger URL must be a lowercase HTTPS origin without a trailing slash."
  }
  validation {
    condition     = var.club_trigger == null ? true : can(regex("^[a-zA-Z0-9-]{1,127}$", var.club_trigger.token_secret_name))
    error_message = "Use an Azure Key Vault secret name containing only letters, digits and hyphens for the Club token."
  }
  validation {
    condition     = var.club_trigger == null || !strcontains(var.image, "@")
    error_message = "Club requires a release version tag so the Patreon job can use its paired Club image."
  }
}

variable "club_login_enabled" {
  description = "Inject the dedicated Club login Key Vault references into the Patreon job."
  type        = bool
  default     = false
  nullable    = false
  validation {
    condition     = !var.club_login_enabled || var.club_trigger != null
    error_message = "Club login requires the Club trigger."
  }
}

variable "club_cutover_enabled" {
  description = "Switch the Patreon job to Club and inject the checkpoint from the digest-club-after-url vault secret."
  type        = bool
  default     = false
  nullable    = false
  validation {
    condition     = !var.club_cutover_enabled || var.club_login_enabled
    error_message = "Club cutover requires Club login to be enabled."
  }
}

variable "jobs_enabled" {
  description = "False prepares the foundation and empty vault. Enable only after every required secret has been copied and verified."
  type        = bool
  default     = false
}

variable "schedules_enabled" {
  description = "False creates Manual jobs. True replaces them with Scheduled jobs after the state handoff."
  type        = bool
  default     = false
  validation {
    condition     = !var.schedules_enabled || var.jobs_enabled
    error_message = "Schedule activation requires jobs_enabled after the dedicated vault secrets are copied and verified."
  }
}

variable "migration_release_verified" {
  description = "Operator attestation that the selected image contains the tested cloud runner and state/delivery safeguards."
  type        = bool
  default     = false
}

variable "namespace" {
  type    = string
  default = "production"
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}$", var.namespace))
    error_message = "Use a simple lowercase state namespace."
  }
}

variable "ghcr_username" {
  description = "GitHub username matching the read:packages PAT; no token values here."
  type        = string
}

variable "key_vault_name" {
  description = "Globally unique name of the dedicated digest vault created by this stack."
  type        = string
  validation {
    condition     = can(regex("^[a-zA-Z][a-zA-Z0-9-]{1,22}[a-zA-Z0-9]$", var.key_vault_name)) && !strcontains(var.key_vault_name, "--")
    error_message = "Vault names require 3-24 letters/digits/hyphens, start with a letter and cannot contain consecutive hyphens."
  }
}

variable "secret_names" {
  description = "Runtime environment name -> secret name in the dedicated digest vault. GHCR_PULL_TOKEN is registry-only. Secret values are copied separately and never managed by Terraform."
  type        = map(string)
  validation {
    condition = alltrue([
      for name, secret_name in var.secret_names :
      can(regex("^[A-Z][A-Z0-9_]*$", name)) && can(regex("^[a-zA-Z0-9-]{1,127}$", secret_name))
    ])
    error_message = "Use uppercase environment names and Azure Key Vault secret names containing only letters, digits and hyphens."
  }
  validation {
    condition = alltrue([
      for name in ["GHCR_PULL_TOKEN", "TG_API_ID", "TG_API_HASH", "TG_SESSION"] : contains(keys(var.secret_names), name)
    ])
    error_message = "Registry and Telegram session secret names are required."
  }
  validation {
    condition = alltrue([
      for name in ["OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"] : !contains(keys(var.secret_names), name)
    ])
    error_message = "Model calls run on the Codex subscription login (codex_auth_secret_name). An API key or access token would move them to metered billing, and the Claude token is no longer used."
  }
  validation {
    condition     = !contains(keys(var.secret_names), "X_COOKIES") && !contains(keys(var.secret_names), "X_COOKIES_PATH")
    error_message = "X cookies are seeded into Blob runtime state, not injected as job environment variables."
  }
  validation {
    condition     = alltrue([for name in keys(var.secret_names) : !startswith(name, "CLUB_")])
    error_message = "Configure the Patreon-only Club integration through club_trigger, separate from shared secret_names."
  }
}

variable "app_env" {
  description = "Reviewed nonsecret application configuration. Keep credentials/cookies and signed URLs in secret_names."
  type        = map(string)
  validation {
    condition = alltrue([
      for name in keys(var.app_env) :
      !can(regex("(TOKEN|SECRET|PASSWORD|COOKIE|SESSION|API_KEY|INGEST_KEY|API_HASH|PROXY_KEY)", name)) &&
      !startswith(name, "DIGEST_CLOUD_") && !contains(["STATE_DB_PATH", "ARCHIVE_DIR", "X_COOKIES_PATH"], name)
    ])
    error_message = "Do not put credentials or cloud-managed paths in app_env; use secret_names for credentials."
  }
  validation {
    condition = alltrue([
      for name in keys(var.app_env) :
      !startswith(name, "ANTHROPIC_") && !startswith(name, "CLAUDE_") && !startswith(name, "FALLBACK_") && name != "CODEX_HOME"
    ])
    error_message = "ANTHROPIC_*, CLAUDE_* and FALLBACK_* settings were replaced by CODEX_MODEL, CODEX_TIMEOUT_SECONDS and CODEX_EFFORT and would be ignored silently. CODEX_HOME is set by this stack."
  }
  validation {
    condition     = alltrue([for name in keys(var.app_env) : !startswith(upper(name), "CLUB_")])
    error_message = "Configure the Patreon-only Club integration through club_trigger, separate from shared app_env."
  }
}

variable "codex_auth_secret_name" {
  description = "Secret in the digest vault that holds the Codex login (auth.json). The jobs read and rewrite it at run time (digest/codex_auth.py); it is never an environment variable and its value never enters Terraform. Seed it before enabling jobs: docs/azure-migration.md, Codex login."
  type        = string
  default     = "digest-codex-auth"
  validation {
    condition     = can(regex("^[a-zA-Z0-9-]{1,127}$", var.codex_auth_secret_name))
    error_message = "Use an Azure Key Vault secret name containing only letters, digits and hyphens."
  }
  validation {
    condition     = !contains(values(var.secret_names), var.codex_auth_secret_name)
    error_message = "The Codex login must not be mapped into a job environment variable through secret_names."
  }
}

variable "alert_email" {
  type        = string
  description = "Recipient retained in the disabled Azure budget notification blocks."
  validation {
    condition     = can(regex("^[^@ ]+@[^@ ]+\\.[^@ ]+$", var.alert_email))
    error_message = "Supply an alert recipient email."
  }
}

variable "monthly_budget" {
  description = "Budget in the Azure subscription billing currency, not necessarily USD. Alerts do not cap spending."
  type        = number
  default     = 5
  validation {
    condition     = var.monthly_budget >= 1
    error_message = "A monthly budget must be at least 1 billing-currency unit."
  }
}

variable "budget_start_date" {
  description = "First day of the deployment month, e.g. 2026-10-01T00:00:00Z."
  type        = string
  validation {
    condition     = can(regex("^[0-9]{4}-[0-9]{2}-01T00:00:00Z$", var.budget_start_date))
    error_message = "Use the first day of the deployment month at UTC midnight."
  }
}
