locals {
  tags = { application = "notification-digest", owner = "toom", managed_by = "terraform" }
  jobs = {
    daytime   = "0 6,12 * * *"
    overnight = "0 0 * * *"
    evening   = "0 18 * * *"
    daily     = "30 18,19 * * *"
    weekly    = "45 19,20 * * 0"
    positions = "25 1,5,9,13,17,21 * * *"
    patreon   = "50 * * * *"
    relay     = "40 * * * *"
    backup    = "15 4 * * *"
  }
  secrets = { for name, secret_name in var.secret_names : name => {
    name = lower(replace(name, "_", "-"))
    url  = "${azurerm_key_vault.digest.vault_uri}secrets/${secret_name}"
  } }
  club_env = var.club_trigger == null ? {} : { CLUB_TRIGGER_URL = var.club_trigger.url }
  club_secret_names = merge(
    var.club_trigger == null ? {} : { CLUB_TRIGGER_TOKEN = var.club_trigger.token_secret_name },
    var.club_login_enabled ? {
      # Values here are Key Vault secret names only.
      for field in ["email", "password"] : "CLUB_LOGIN_${upper(field)}" => "digest-club-${field}"
    } : {},
    var.club_cutover_enabled ? { CLUB_AFTER_URL = "digest-club-after-url" } : {},
  )
  club_secrets = {
    for name, secret_name in local.club_secret_names : name => {
      name = lower(replace(name, "_", "-"))
      url  = "${azurerm_key_vault.digest.vault_uri}secrets/${secret_name}"
    }
  }
  patreon_source_env = toset(["PATREON_CAMPAIGN_ID", "PATREON_SESSION_COOKIE"])
  job_secrets = {
    for job in keys(local.jobs) : job => merge(
      { for name, secret in local.secrets : name => secret if !local.retire_patreon_source[job] || !contains(local.patreon_source_env, name) },
      job == "patreon" ? local.club_secrets : {},
    )
  }
  retire_patreon_source = { for job in keys(local.jobs) : job => job == "patreon" && var.club_cutover_enabled }
  # Keep private overrides from selecting a different model for a single task.
  model_env = {
    CODEX_MODEL      = "gpt-6.3-astra"
    CODEX_EFFORT     = "medium"
    TRANSLATE_MODEL  = "gpt-6.3-astra"
    TRANSLATE_EFFORT = "low"
  }
  # Leave optional settings absent when the application defaults already apply.
  optional_model_env = {
    VERIFY_DAILY_MODEL       = local.model_env.CODEX_MODEL
    VERIFY_DAILY_EFFORT      = local.model_env.CODEX_EFFORT
    CONTEXT_MODEL            = local.model_env.CODEX_MODEL
    TRANSLATE_MODEL_FALLBACK = ""
  }
  job_env = merge(
    var.app_env,
    local.model_env,
    { for k, v in local.optional_model_env : k => v if contains(keys(var.app_env), k) },
    local.cloud_env,
  )
  cloud_env = {
    DIGEST_CLOUD_ACCOUNT_URL        = azurerm_storage_account.state.primary_blob_endpoint
    DIGEST_CLOUD_CONTAINER          = azurerm_storage_container.state.name
    DIGEST_CLOUD_NAMESPACE          = var.namespace
    DIGEST_CLOUD_DATA_DIR           = "/data"
    DIGEST_CLOUD_IDENTITY_CLIENT_ID = azurerm_user_assigned_identity.runner.client_id
    # The Codex login: restored from this secret into CODEX_HOME while the job
    # holds the state lease, stored back when the CLI refreshed it.
    DIGEST_CLOUD_CODEX_AUTH_SECRET_URL = "${azurerm_key_vault.digest.vault_uri}secrets/${var.codex_auth_secret_name}"
    CODEX_HOME                         = "/home/digest/.codex"
    STATE_DB_PATH                      = "/data/state.db"
    ARCHIVE_DIR                        = "/data/archive"
    X_COOKIES_PATH                     = "/data/x-cookies.json"
    # Checkpoint only changed chunks (ADR 14). Rollback: "bundle"; never roll
    # the image back past the release that reads snapshots while one is retained.
    DIGEST_CLOUD_STATE_FORMAT = "objects"
  }
  backup_env = {
    DIGEST_CLOUD_BACKUP_ACCOUNT_URL        = azurerm_storage_account.backup.primary_blob_endpoint
    DIGEST_CLOUD_BACKUP_CONTAINER          = azurerm_storage_container.backup.name
    DIGEST_CLOUD_BACKUP_IDENTITY_CLIENT_ID = azurerm_user_assigned_identity.backup_writer.client_id
  }
}

resource "azurerm_resource_group" "digest" {
  name     = var.resource_group_name
  location = var.location
  tags     = local.tags
  lifecycle { prevent_destroy = true }
}

resource "azurerm_storage_account" "state" {
  name                            = var.storage_account_name
  resource_group_name             = azurerm_resource_group.digest.name
  location                        = var.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  tags                            = local.tags
  blob_properties {
    # Every pruned 32 MB bundle bills as live data for the whole window, so
    # 14 days held ~60 GB of deleted bundles. Three days still covers a bad
    # prune; the backup account keeps the independent 30-day copies.
    delete_retention_policy { days = 3 }
    container_delete_retention_policy { days = 7 }
  }
  # The runner prunes immutable checkpoints by reference under the shared
  # manifest lease; an age-only lifecycle rule would delete live state.
  lifecycle { prevent_destroy = true }
}

resource "azurerm_storage_container" "state" {
  name                  = "digest-state"
  storage_account_id    = azurerm_storage_account.state.id
  container_access_type = "private"
  lifecycle { prevent_destroy = true }
}

resource "azurerm_log_analytics_workspace" "digest" {
  name                = "notification-digest-logs"
  resource_group_name = azurerm_resource_group.digest.name
  location            = var.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  daily_quota_gb      = 0.1
  tags                = local.tags
}

resource "azurerm_container_app_environment" "digest" {
  name                       = "notification-digest"
  resource_group_name        = azurerm_resource_group.digest.name
  location                   = var.location
  logs_destination           = "log-analytics"
  log_analytics_workspace_id = azurerm_log_analytics_workspace.digest.id
  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
  tags = local.tags
}

resource "azurerm_user_assigned_identity" "runner" {
  name                = "notification-digest-runner"
  resource_group_name = azurerm_resource_group.digest.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_role_assignment" "state" {
  scope                = azurerm_storage_container.state.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.runner.principal_id
}

resource "azurerm_role_assignment" "secrets" {
  scope                = azurerm_key_vault.digest.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.runner.principal_id
}

# The runner reads every digest secret (above) and rewrites exactly one: the
# Codex login, which the CLI refreshes in place (digest/codex_auth.py).
resource "azurerm_role_assignment" "codex_auth" {
  count                = var.jobs_enabled ? 1 : 0
  scope                = "${azurerm_key_vault.digest.id}/secrets/${var.codex_auth_secret_name}"
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = azurerm_user_assigned_identity.runner.principal_id
}

resource "azurerm_key_vault" "digest" {
  name                       = var.key_vault_name
  location                   = var.location
  resource_group_name        = azurerm_resource_group.digest.name
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  purge_protection_enabled   = true
  soft_delete_retention_days = 7
  tags                       = local.tags
  lifecycle { prevent_destroy = true }
}

# Identity metadata only. Secret values are copied by the separate migration
# tool and must never enter Terraform configuration, plans or state.
data "azurerm_client_config" "current" {}

resource "azurerm_container_app_job" "digest" {
  # Create jobs only after all referenced vault secrets have been copied and
  # verified. Even Manual jobs resolve Key Vault references during creation.
  for_each                     = var.jobs_enabled ? local.jobs : {}
  name                         = "digest-${each.key}"
  resource_group_name          = azurerm_resource_group.digest.name
  location                     = var.location
  container_app_environment_id = azurerm_container_app_environment.digest.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 3000
  replica_retry_limit          = 0
  identity {
    type = "UserAssigned"
    identity_ids = concat(
      [azurerm_user_assigned_identity.runner.id],
      each.key == "backup" ? [azurerm_user_assigned_identity.backup_writer.id] : []
    )
  }
  dynamic "manual_trigger_config" {
    for_each = var.schedules_enabled ? [] : [1]
    content {
      parallelism              = 1
      replica_completion_count = 1
    }
  }
  dynamic "schedule_trigger_config" {
    for_each = var.schedules_enabled ? [1] : []
    content {
      cron_expression          = each.value
      parallelism              = 1
      replica_completion_count = 1
    }
  }
  dynamic "secret" {
    for_each = local.job_secrets[each.key]
    content {
      name                = secret.value.name
      identity            = azurerm_user_assigned_identity.runner.id
      key_vault_secret_id = secret.value.url
    }
  }
  registry {
    server               = "ghcr.io"
    username             = var.ghcr_username
    password_secret_name = local.secrets["GHCR_PULL_TOKEN"].name
  }
  template {
    container {
      name    = "digest"
      image   = each.key == "patreon" && var.club_trigger != null ? "${var.image}-club" : var.image
      cpu     = 0.5
      memory  = "1Gi"
      command = ["python", "-m", "digest.cloud_run"]
      args    = [each.key]
      dynamic "env" {
        for_each = merge(
          { for name, value in local.job_env : name => value if !local.retire_patreon_source[each.key] || !contains(local.patreon_source_env, name) },
          each.key == "backup" ? local.backup_env : {},
          each.key == "patreon" ? local.club_env : {},
        )
        content {
          name = env.key
          # Not secrets, but personal (chat ids, addresses), and this repository's
          # workflow logs are public: a plan prints "(sensitive value)" instead.
          # Names stay readable so a plan can still be reviewed. The plan JSON
          # that scripts/azure_release_guard.py compares keeps the real values.
          value = sensitive(env.value)
        }
      }
      dynamic "env" {
        for_each = { for name, secret in local.job_secrets[each.key] : name => secret if name != "GHCR_PULL_TOKEN" }
        content {
          name        = env.key
          secret_name = env.value.name
        }
      }
    }
  }
  lifecycle {
    precondition {
      condition     = !var.schedules_enabled || (var.migration_release_verified && var.image != "ghcr.io/dezoxy/notification-digest:0.28.0")
      error_message = "Scheduled activation requires a verified migration image; baseline 0.28.0 has no cloud runner."
    }
    precondition {
      condition     = length(setintersection(toset(keys(local.job_env)), toset(keys(var.secret_names)))) == 0
      error_message = "An environment variable must have exactly one nonsecret value or secret reference."
    }
  }
  tags       = local.tags
  depends_on = [azurerm_role_assignment.state, azurerm_role_assignment.secrets, azurerm_role_assignment.codex_auth, azurerm_role_assignment.backup_writer]
}
