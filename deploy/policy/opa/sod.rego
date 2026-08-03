# Separation of Duties
#
# The `SoDEvaluator` computes the caller/capability duty intersection
# in Python and passes a single boolean `sod_conflict` to this bundle.
# Keeping the bundle trivial is intentional: rule text is stable and
# the actual set logic lives in a place we can unit-test cheaply.

package cf.sod

default allow = false

deny[msg] {
    msg := "sod violation: caller holds a duty tag required by this capability"
    input.caller.sod_conflict == true
}

allow {
    input.caller.sod_conflict == false
}
