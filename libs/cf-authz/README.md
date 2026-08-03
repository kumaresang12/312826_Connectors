# cf-authz

Relationship-based authorization for the connector framework.

Implements the OpenFGA-compatible half of the Phase 9 policy plane:

- `FGAClient` — protocol every backend implements (`check`, `write`,
  `read`, `list_objects`).
- `InMemoryFGAClient` — deny-by-default tuple store with a minimal
  relationship walker that understands the model's `union`, `this`, and
  `computed_userset` forms. Used by tests and by the local dev control
  plane; the reference model at `deploy/policy/openfga/model.fga`
  describes `tenant -> connector -> tool` with `can_invoke` computed
  from `member` + `owner`.
- `HTTPOpenFGAClient` — wire client for a real OpenFGA server (opt-in
  via `pip install cf-authz[http]`). Never imported at package load.
- `AuthorizationModel` / `parse_fga_model()` — minimal `.fga` DSL
  loader sufficient for the reference model. Anything the parser
  doesn't recognise raises `AuthorizationModelError` — we do not
  silently accept unfamiliar constructs.

Pair this with `cf-policy` (rule-based, OPA-compatible) at the runtime
worker edge: an `ACTION`-classified capability requires **both** a
matching tuple (`FGAClient.check`) *and* an OPA `allow` decision.
