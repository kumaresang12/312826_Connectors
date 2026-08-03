# Wave graduation
#
# A capability declares `wave_target` (FOUNDATION | W1 | W2 | W3).
# A tenant carries the highest wave they've been enrolled into.
# Enrolment is a lattice: a W2 tenant may run W2, W1, and FOUNDATION
# capabilities, but not W3.

package cf.wave

default allow = false

# FOUNDATION capabilities run on every enrolled tenant.
allow {
    input.capability.wave_target == "FOUNDATION"
}

# Exact-match on every wave.
allow {
    input.capability.wave_target == "W1"
    input.tenant.wave in {"W1", "W2", "W3"}
}

allow {
    input.capability.wave_target == "W2"
    input.tenant.wave in {"W2", "W3"}
}

allow {
    input.capability.wave_target == "W3"
    input.tenant.wave == "W3"
}

# Everything else falls through to the default deny.
deny[msg] {
    msg := "wave: capability's wave target exceeds the tenant's enrolment"
    input.capability.wave_target == "W3"
    input.tenant.wave in {"FOUNDATION", "W1", "W2"}
}

deny[msg] {
    msg := "wave: capability's wave target exceeds the tenant's enrolment"
    input.capability.wave_target == "W2"
    input.tenant.wave in {"FOUNDATION", "W1"}
}

deny[msg] {
    msg := "wave: capability's wave target exceeds the tenant's enrolment"
    input.capability.wave_target == "W1"
    input.tenant.wave == "FOUNDATION"
}
