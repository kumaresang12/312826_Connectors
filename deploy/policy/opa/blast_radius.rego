# Blast-radius vs risk-tier gate
#
# The manifest declares a `blast_radius` (SINGLE_TENANT | TENANT |
# MULTI_TENANT | GLOBAL); the tenant carries a `risk_tier`
# (LOW | MEDIUM | HIGH). High-risk tenants must not run capabilities
# whose blast is TENANT-or-wider.

package cf.blast_radius

default allow = false

deny[msg] {
    msg := "blast-radius: HIGH-risk tenant may not run TENANT-blast capabilities"
    input.tenant.risk_tier == "HIGH"
    input.capability.blast_radius in {"TENANT", "MULTI_TENANT", "GLOBAL"}
}

deny[msg] {
    msg := "blast-radius: MEDIUM-risk tenant may not run MULTI_TENANT-blast capabilities"
    input.tenant.risk_tier == "MEDIUM"
    input.capability.blast_radius in {"MULTI_TENANT", "GLOBAL"}
}

deny[msg] {
    msg := "blast-radius: GLOBAL-blast capabilities require an operator override"
    input.capability.blast_radius == "GLOBAL"
}

allow {
    input.capability.blast_radius == "SINGLE_TENANT"
}

allow {
    input.tenant.risk_tier == "LOW"
    input.capability.blast_radius in {"SINGLE_TENANT", "TENANT"}
}
