package connectors.allowlist

############################
# Default policy
############################
default allow = false

allow if {
    tenant_allows[input.tenant_id]
    input.operation in operations_allow[input.tenant_id]
}

############################
# Tenant allowlist
############################
tenant_allows := {
    "t1": true,
    "t2": true,
    "t3": true,
    "t4": true,
    "t5": true,
    "default_tenant": true,
    "tenant_1": true
}

############################
# Operations per tenant
############################
operations_allow := {
    "t1": ["invoke_tools", "list_tools", "get-account"],
    "t2": ["list_tools"],
    "t3": ["invoke_tools"],
    "t4": ["invoke_tools", "list_tools"],
    "t5": [],
        "tenant_1": ["list_tools"],
    "default_tenant": ["invoke_tools", "list_tools"]
}


############################
# Reason
############################
reason := msg if {
    allow
    msg := sprintf(
        "Tenant %v is allowed to perform operation %v in region %v",
        [input.tenant_id, input.operation, input.region]
    )
}

reason := msg if {
    not allow
    msg := sprintf(
        "Tenant %v is NOT allowed to perform operation %v in region %v",
        [input.tenant_id, input.operation, input.region]
    )
}
