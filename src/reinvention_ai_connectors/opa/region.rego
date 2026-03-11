package connectors.region

############################
# Default policy
############################
default allow = false

allow if {
    tenant_allows[input.tenant_id]
    input.region in regions_allow[input.tenant_id]
}

############################
# Tenant allowlist (must be defined for safe ref)
############################
tenant_allows := {
    "t1": true,
    "t2": true,
    "t3": true,
    "t4": true,
    "t5": true,
    "tenant_1": true,
    "default_tenant": true
}

############################
# Regions per tenant
############################
regions_allow := {
    "t1": ["US-EAST", "EU-WEST", "AP-SOUTH"],
    "t2": ["US-EAST", "AP-SOUTH"],
    "t3": ["AP-SOUTH"],
    "t4": ["US-EAST", "EU-WEST"],
    "t5": [],
    "tenant_1": ["AP-SOUTH"],
    "default_tenant": ["US-EAST", "EU-WEST"]
}


############################
# Reason
############################
reason := msg if {
    allow
    msg := sprintf(
        "Tenant %v is allowed to perform operation in region %v",
        [input.tenant_id, input.region]
    )
}

reason := msg if {
    not allow
    msg := sprintf(
        "Tenant %v is NOT allowed to perform operation in region %v",
        [input.tenant_id, input.region]
    )
}
