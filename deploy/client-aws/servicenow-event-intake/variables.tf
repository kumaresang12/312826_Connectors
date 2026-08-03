variable "name_prefix" {
  description = "Prefix for every resource name, e.g. the tenant slug."
  type        = string
}

variable "tags" {
  description = "Tags applied to every resource."
  type        = map(string)
  default     = {}
}

# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------

variable "event_tables" {
  description = <<-EOT
    ServiceNow tables allowed onto the bus. Defaults to the two the
    landscape scopes: incidents and Event Management alerts. Keep this in
    step with the connection's `event_tables` config — the connector
    drops anything not on its own allowlist, so widening one without the
    other silently discards events.
  EOT
  type        = list(string)
  default     = ["incident", "em_alert"]
}

# ---------------------------------------------------------------------------
# Authentication (the client's IdP, not the platform's)
# ---------------------------------------------------------------------------

variable "oauth_issuer" {
  description = "JWT issuer URL the API Gateway authorizer trusts."
  type        = string
}

variable "oauth_audiences" {
  description = "Accepted `aud` claims for the inbound bearer token."
  type        = list(string)
}

# ---------------------------------------------------------------------------
# Platform access
# ---------------------------------------------------------------------------

variable "platform_principal_arn" {
  description = "Platform principal permitted to assume the reader role."
  type        = string
}

variable "platform_external_id" {
  description = <<-EOT
    Shared external id required on the assume-role call. Guards against
    the confused-deputy problem: knowing the role ARN alone is not enough
    to assume it.
  EOT
  type        = string
  sensitive   = true
}

# ---------------------------------------------------------------------------
# Queue tuning
# ---------------------------------------------------------------------------

variable "visibility_timeout_seconds" {
  description = "Must exceed the consumer's worst-case batch processing time."
  type        = number
  default     = 300
}

variable "retention_seconds" {
  description = "How long an undelivered event survives on the main queue."
  type        = number
  default     = 345600 # 4 days
}

variable "dlq_retention_seconds" {
  description = <<-EOT
    DLQ retention. Longer than the main queue on purpose: the DLQ is what
    someone inspects on Monday after a Friday-night failure.
  EOT
  type        = number
  default     = 1209600 # 14 days
}

variable "max_receive_count" {
  description = "Failed deliveries before an event is moved to the DLQ."
  type        = number
  default     = 5
}

# ---------------------------------------------------------------------------
# Ingress throttling
# ---------------------------------------------------------------------------

variable "throttle_rate" {
  description = "Steady-state request/sec ceiling at the gateway."
  type        = number
  default     = 50
}

variable "throttle_burst" {
  description = "Burst ceiling, sized for a bulk update touching many records."
  type        = number
  default     = 200
}
