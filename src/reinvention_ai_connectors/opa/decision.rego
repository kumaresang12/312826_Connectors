package connectors.decision

default allow = false
default reason = "Denied by default (not all policies passed)"

###########################
# Enable policies dynamically
###########################
allowlist_enabled if {
    input.operation
    input.tenant_id
}

quota_enabled if {
    input.quota
    input.usage_count
}

region_enabled if {
    input.region
    input.tenant_id
}

###########################
# (not enabled) OR (enabled and allows) for each policy
###########################
allowlist_ok if {
    not allowlist_enabled
}
allowlist_ok if {
    data.connectors.allowlist.allow
}

quota_ok if {
    not quota_enabled
}
quota_ok if {
    data.connectors.quota.allow
}

region_ok if {
    not region_enabled
}
region_ok if {
    data.connectors.region.allow
}

###########################
# AND logic: all enabled policies must allow
###########################
allow if {
    allowlist_ok
    quota_ok
    region_ok
}

###########################
# Aggregate reasons only from policies that denied (enabled but not ok)
###########################
reason := concat("\n", all_messages) if {
    all_messages := array.concat(
        array.concat(
            [data.connectors.allowlist.reason | allowlist_enabled; not data.connectors.allowlist.allow],
            [data.connectors.quota.reason | quota_enabled; not data.connectors.quota.allow]
        ),
        [data.connectors.region.reason | region_enabled; not data.connectors.region.allow]
    )
    count(all_messages) > 0
}
