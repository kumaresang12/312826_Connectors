# Residency (P-16, Phase 12)
#
# Cross-border data policy. Callers stamp two hints on the input:
#
#   * ``input.tenant.residency_mismatch``: boolean derived by the
#     scheduler's ``PoolSelector`` (Phase 12) or a pre-Phase-12
#     precomputed flag. When true, target pool and tenant pool are
#     in different regions.
#   * ``input.manifest.data_class``: sensitivity bucket declared by
#     the connector manifest (``PII``, ``PHI``, ``FINANCIAL``,
#     ``GXP``, ``RESTRICTED``, or ``PUBLIC``).
#   * ``input.manifest.cross_border_block`` (Phase 12): when true,
#     ANY mismatch denies -- used for GxP / PRC workloads.
#
# Regulated data classes deny on mismatch; PUBLIC is never gated
# unless ``cross_border_block`` is set.
#
# See ``deploy/policy/opa/data/residency_pools.json`` for the
# pool -> region catalogue the Python side consults when deriving the
# ``residency_mismatch`` flag. The scheduler consults that catalogue
# via :class:`scheduler.InMemoryPoolSelector` and stamps the derived
# value on ``input.tenant.residency_mismatch`` before invoking OPA,
# so this bundle stays compatible with the ``cf-policy`` subset
# parser used by the platform.

package cf.residency

default allow = false

# ----- Deny rules ---------------------------------------------------

deny[msg] {
    msg := "residency violation: PII data crosses tenant residency boundary"
    input.tenant.residency_mismatch == true
    input.manifest.data_class == "PII"
}

deny[msg] {
    msg := "residency violation: PHI data crosses tenant residency boundary"
    input.tenant.residency_mismatch == true
    input.manifest.data_class == "PHI"
}

deny[msg] {
    msg := "residency violation: FINANCIAL data crosses tenant residency boundary"
    input.tenant.residency_mismatch == true
    input.manifest.data_class == "FINANCIAL"
}

deny[msg] {
    msg := "residency violation: GXP data crosses tenant residency boundary"
    input.tenant.residency_mismatch == true
    input.manifest.data_class == "GXP"
}

deny[msg] {
    msg := "residency violation: RESTRICTED data crosses tenant residency boundary"
    input.tenant.residency_mismatch == true
    input.manifest.data_class == "RESTRICTED"
}

# Cross-border block flag: any mismatch denies, irrespective of data
# class. Used for GxP / PRC workloads that must not leave region even
# for a technically-PUBLIC payload.
deny[msg] {
    msg := "residency violation: cross-border block enabled and target pool is out of region"
    input.tenant.residency_mismatch == true
    input.manifest.cross_border_block == true
}

# ----- Allow rules --------------------------------------------------

# In-region traffic is always fine.
allow {
    input.tenant.residency_mismatch == false
}

# PUBLIC data is never gated (unless a cross_border_block deny above
# fired first).
allow {
    input.manifest.data_class == "PUBLIC"
}
