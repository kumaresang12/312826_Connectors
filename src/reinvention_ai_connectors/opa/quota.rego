package connectors.quota

default allow = false

allow if {
    input.quota
    input.usage_count
    quota_remaining := input.quota[input.operation] - input.usage_count
    quota_remaining > 0
}

reason := msg if {
    allow
    msg := sprintf(
        "Tenant %v has quota to perform operation %v (%v remaining)",
        [input.tenant_id, input.operation, input.quota[input.operation] - input.usage_count]
    )
}

reason := msg if {
    not allow
    msg := sprintf(
        "Tenant %v has exceeded quota for operation %v",
        [input.tenant_id, input.operation]
    )
}
