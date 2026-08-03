# Package lifecycle transition

## Summary
A connector version is being moved between lifecycle states
(`draft -> verified -> published -> deprecated -> retired`). This
runbook is the checklist the owner walks through before making the
call.

## Symptoms
Not applicable — this is a scheduled operation.

## First check
`GET /v1/packages/{name}/versions/{version}` returns the current
`lifecycle` and a `Deprecation` header if applicable.

## Diagnosis / preflight
1. Confirm the target state is the next legal one (see
   `control_plane_api/lifecycle.py`).
2. If moving to `DEPRECATED`, publish a customer notice with the
   target sunset date.
3. If moving to `RETIRED`, confirm no active deployment references
   the version.

## Action
`POST /v1/packages/{name}/versions/{version}/lifecycle` with
`{"target": "<state>"}`. The API validates the transition, appends
an audit row (`package.lifecycle`), and fans out through the event
bus.

## Rollback
Every legal transition has a reverse only from `VERIFIED -> DRAFT`.
`PUBLISHED`, `DEPRECATED`, and `RETIRED` are forward-only; a mistake
requires publishing a new version.

## References
- State machine: `services/control-plane-api/src/control_plane_api/lifecycle.py`.
- Endpoint: `services/control-plane-api/src/control_plane_api/routers/packages.py`.
