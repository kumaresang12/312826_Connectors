# Change window
#
# W2 and W3 capabilities may only run inside a declared change window.
# The `ChangeWindowEvaluator` does the interval arithmetic in Python
# and hands us a single boolean `in_window`. FOUNDATION and W1 are
# exempt.

package cf.change_window

default allow = false

allow {
    input.capability.wave_target == "FOUNDATION"
}

allow {
    input.capability.wave_target == "W1"
}

allow {
    input.capability.wave_target == "W2"
    input.request.in_window == true
}

allow {
    input.capability.wave_target == "W3"
    input.request.in_window == true
}

deny[msg] {
    msg := "change-window: W2 capability outside declared change window"
    input.capability.wave_target == "W2"
    input.request.in_window == false
}

deny[msg] {
    msg := "change-window: W3 capability outside declared change window"
    input.capability.wave_target == "W3"
    input.request.in_window == false
}
