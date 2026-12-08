resource "azurerm_consumption_budget_resource_group" "digest" {
  name              = "notification-digest-monthly"
  resource_group_id = azurerm_resource_group.digest.id
  amount            = var.monthly_budget
  time_grain        = "Monthly"
  time_period { start_date = var.budget_start_date }
  dynamic "notification" {
    for_each = toset([80, 100])
    content {
      enabled        = false
      threshold      = notification.value
      threshold_type = "Actual"
      operator       = "GreaterThanOrEqualTo"
      contact_emails = [var.alert_email]
    }
  }
}
