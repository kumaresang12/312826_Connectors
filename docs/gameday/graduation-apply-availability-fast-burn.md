---
alert: GraduationApplyAvailabilityBudgetBurnFast
slo: graduation_apply_availability
runbook: docs/runbooks/graduation-apply-availability-fast-burn.md
---

# Graduation apply availability — fast burn

## Preconditions
- Control plane reachable at `$CF_CONTROL_PLANE_URL` with the
  graduation router mounted (Phase 14+).
- A seeded package with at least one `PROPOSED` graduation record
  ready to be applied — otherwise there is no baseline traffic to
  the `/apply` and `/reject` endpoints.
- A load generator issuing at least 6 rpm of `POST
  /v1/graduation/{id}/apply` and `/reject` calls against seed
  records for the last hour.

## Injection
Inject a 3% synthetic 5xx rate against the graduation router path
prefix for 5 minutes:

```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic add -t reject_connection -a rate=0.03 \
    -n grad-fast graduation-router
```

If toxiproxy is not proxying the graduation path specifically, an
equivalent injection is to make the `GraduationStore` raise on
every third `apply()` call — the store is behind a Protocol so a
fake can be dropped in for the duration of the exercise.

## Expected alert(s)
- `GraduationApplyAvailabilityBudgetBurnFast` fires within 2 minutes.
- Neither the medium nor slow-burn variants fire.

## Expected runbook step
From `docs/runbooks/graduation-apply-availability-fast-burn.md`:

> Inspect `cf_graduation_apply_latency_seconds_bucket` and
> `cf_http_requests_total{route="/v1/graduation/*/apply"}` side by
> side. A latency spike with a stable request rate means the store
> is the fault; a request-rate spike with stable latency means an
> operator is retrying.

Confirm the responder correctly distinguishes those two cases.

## Recovery
```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic remove -n grad-fast graduation-router
```

Verify:
- The alert resolves within 5 minutes.
- `sli:graduation_apply_availability:error_ratio_1h` returns below
  0.0144 on the next scrape.
