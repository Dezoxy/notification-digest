mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id       = "00000000-0000-0000-0000-000000000001"
      subscription_id = "00000000-0000-0000-0000-000000000002"
    }
  }
}

variables {
  storage_account_name        = "digesttriggerteststate"
  backup_storage_account_name = "digesttriggertestbackup"
  ghcr_username               = "example"
  key_vault_name              = "digest-trigger-test"
  alert_email                 = "digest@example.test"
  budget_start_date           = "2026-10-01T00:00:00Z"
  image                       = "ghcr.io/dezoxy/notification-digest:2026.12.16"
  jobs_enabled                = true
  migration_release_verified  = true
  app_env                     = {}
  secret_names = {
    GHCR_PULL_TOKEN = "test-registry-token"
    TG_API_ID       = "test-telegram-id"
    TG_API_HASH     = "test-telegram-hash"
    TG_SESSION      = "test-telegram-session"
  }
}

run "schedules_keep_patreon_manual" {
  command = plan

  variables {
    schedules_enabled = true
  }

  assert {
    condition = (
      length(azurerm_container_app_job.digest) == 9 &&
      length(azurerm_container_app_job.digest["patreon"].manual_trigger_config) == 1 &&
      length(azurerm_container_app_job.digest["patreon"].schedule_trigger_config) == 0
    )
    error_message = "The nine jobs must include Patreon as a manual-only job."
  }

  assert {
    condition = alltrue([
      for name, job in azurerm_container_app_job.digest :
      length(job.manual_trigger_config) == 0 && length(job.schedule_trigger_config) == 1
      if name != "patreon"
    ])
    error_message = "Each of the other eight jobs must have a schedule and no manual trigger when schedules are enabled."
  }
}

run "global_pause_keeps_all_jobs_manual" {
  command = plan

  variables {
    schedules_enabled = false
  }

  assert {
    condition = (
      length(azurerm_container_app_job.digest) == 9 &&
      alltrue([
        for job in values(azurerm_container_app_job.digest) :
        length(job.manual_trigger_config) == 1 && length(job.schedule_trigger_config) == 0
      ])
    )
    error_message = "Disabling schedules must retain all nine jobs with manual triggers only."
  }
}
