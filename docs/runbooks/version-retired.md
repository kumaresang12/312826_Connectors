# Version retired

## Summary
A client is trying to deploy a connector version that has been moved
to `RETIRED`. The control-plane API returns 410 Gone.

## Symptoms
- Deploy request returns HTTP 410 with body
  `{"detail": "<name> <version> is retired and cannot back new deployments"}`.
- A `package.lifecycle` audit row shows the previous
  `DEPRECATED -> RETIRED` transition.

## First check
`GET /v1/packages/{name}/versions` and inspect the `lifecycle` field
on the requested version.

## Diagnosis
The transition is intentional; the tenant needs to move to a newer
version. Cross-check the deprecation notice that went out when the
version transitioned to `DEPRECATED`.

## Mitigation
- Direct the tenant to the latest non-retired version:
  `GET /v1/packages/{name}/versions` returns them sorted by
  `created_at`.
- Escalate to the platform team if the tenant has a legitimate
  need to run the retired version (rare; requires re-publishing
  under a new version string).

## Rollback
Retirement is forward-only. Publishing a new version with the same
manifest is the recovery path; the old version stays retired.

## References
- State machine: `services/control-plane-api/src/control_plane_api/lifecycle.py`.
- Related runbooks: `package-lifecycle-transition.md`.
