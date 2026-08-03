"""Capability model and its supporting enums.

A `Capability` is one thing a connector can do (e.g. `list_orders`,
`stream_events`, `upsert_user`). It carries its own delivery semantic
and declared traits, so the runtime knows how to schedule and validate
it without reading connector code.

Reconciliation with ``docs/connectors-requirement/connector_build_requirements.md``
(§0 "Tool classification & gates", "Wave model") added the optional
register-metadata fields ``classification``, ``blast_radius``, ``gate``,
``hints``, ``sod_tags``, and ``wave_target``. All default to the
lowest-privilege setting so pre-reconciliation connectors keep loading.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from cf_core._base import CFModel


class DeliverySemantic(StrEnum):
    """Delivery guarantee for a single capability.

    See ADR-0003. The platform default is `AT_LEAST_ONCE`; the other two
    values are per-capability opt-ins.
    """

    AT_LEAST_ONCE = "at_least_once"
    EXACTLY_ONCE = "exactly_once"
    AT_MOST_ONCE = "at_most_once"


class CapabilityMode(StrEnum):
    """How the capability is invoked by the runtime.

    - `REQUEST_RESPONSE`: synchronous call, one plan → one result.
    - `BATCH`: bounded pull with checkpoints per partition.
    - `STREAM`: unbounded pull; runs until cancelled.
    - `WEBHOOK`: push from the target; runtime hosts an inbound edge.
    """

    REQUEST_RESPONSE = "request_response"
    BATCH = "batch"
    STREAM = "stream"
    WEBHOOK = "webhook"


class CapabilityTrait(StrEnum):
    """Optional traits declared per capability.

    Each trait corresponds to a mixin in `cf-sdk`. Advertising a trait
    here is a promise that the plugin implements that mixin; conformance
    tests verify the promise.
    """

    PAGINATION = "pagination"
    CDC = "cdc"
    BATCHING = "batching"
    STREAMING = "streaming"
    CHUNKING = "chunking"


class Classification(StrEnum):
    """Register tool classification (R / W / Action / Event).

    Drawn from ``connector_build_requirements.md`` §0. Determines the
    default gate the policy plane applies:

    - ``READ`` -> auto (after OpenFGA entitlement)
    - ``WRITE`` -> policy (OPA) or human (Teams Adaptive Card)
    - ``ACTION`` -> human or JIT (fresh approval + Vault short-TTL cred)
    - ``EVENT`` -> inbound; no gate (dedup + HMAC verify at the edge)
    """

    READ = "read"
    WRITE = "write"
    ACTION = "action"
    EVENT = "event"


class BlastRadius(StrEnum):
    """How much damage a bad invocation can do.

    Feeds gate selection, change-window rules, and ring-rollout caps
    enforced by the policy plane (Phase 9).
    """

    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Gate(StrEnum):
    """Approval mechanism required to invoke a capability.

    - ``AUTO`` -- OpenFGA entitlement check only.
    - ``POLICY`` -- an OPA rule set must allow the call.
    - ``HUMAN`` -- a Teams Adaptive Card approval must be recorded.
    - ``JIT`` -- fresh approval **plus** a short-TTL credential minted by
      Vault at invocation time (used for destructive privileged actions).
    """

    AUTO = "auto"
    POLICY = "policy"
    HUMAN = "human"
    JIT = "jit"


class Wave(StrEnum):
    """Rollout wave a capability targets.

    Foundation -> W1 (reads + event-in, auto) -> W2 (policy-gated
    writes, dry-run mandatory) -> W3 (JIT-elevated destructive actions).
    Graduation between waves is gated by the eval-harness (Phase 14).
    """

    FOUNDATION = "foundation"
    W1 = "w1"
    W2 = "w2"
    W3 = "w3"


class Capability(CFModel):
    """One operation a connector exposes."""

    name: str = Field(
        ...,
        pattern=r"^[a-z][a-z0-9_]{1,62}[a-z0-9]$",
        description="Snake-case identifier, unique within the connector.",
    )
    display_name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(..., min_length=1, max_length=2000)

    mode: CapabilityMode
    delivery_semantic: DeliverySemantic = DeliverySemantic.AT_LEAST_ONCE
    traits: frozenset[CapabilityTrait] = Field(default_factory=frozenset)

    input_schema_ref: str | None = Field(
        default=None,
        description=(
            "Reference to a schema in the schema registry (e.g. "
            "'avro://cf/orders_input/v1'). None means schemaless."
        ),
    )
    output_schema_ref: str | None = None

    idempotency_required: bool = Field(
        default=True,
        description=(
            "If true, callers MUST provide an Idempotency-Key when "
            "invoking this capability via the northbound REST plane."
        ),
    )

    # ------------------------------------------------------------------
    # Register-metadata fields (reconciliation with
    # docs/connectors-requirement/connector_build_requirements.md).
    # All optional with lowest-privilege defaults so existing connectors
    # and test fixtures keep validating unchanged.
    # ------------------------------------------------------------------

    classification: Classification | None = Field(
        default=None,
        description=(
            "R / W / Action / Event tag from the connector register. "
            "None means 'not yet classified' -- the policy plane treats "
            "this as read-only until an explicit value is set."
        ),
    )
    blast_radius: BlastRadius = Field(
        default=BlastRadius.NONE,
        description="Worst-case damage a bad invocation can cause.",
    )
    gate: Gate = Field(
        default=Gate.AUTO,
        description=(
            "Approval mechanism required at invocation time. Must be "
            "HUMAN or JIT when classification is ACTION."
        ),
    )
    hints: frozenset[str] = Field(
        default_factory=frozenset,
        description=(
            "MCP-style hints such as 'readOnlyHint', 'idempotentHint', "
            "'destructiveHint', 'dryRunSupported'. Free-form strings; "
            "the northbound MCP surface surfaces them verbatim."
        ),
    )
    sod_tags: frozenset[str] = Field(
        default_factory=frozenset,
        description=(
            "Segregation-of-duties tags evaluated by Rego against the "
            "caller's session-held duties (Phase 9 policy plane)."
        ),
    )
    wave_target: Wave | None = Field(
        default=None,
        description=(
            "Rollout wave this capability is targeting. None means "
            "'not yet scheduled for a wave'."
        ),
    )

    @model_validator(mode="after")
    def _action_requires_human_or_jit(self) -> Capability:
        """Enforce the register's gate-vs-classification invariant.

        A capability tagged as ACTION always has a destructive or
        privileged effect; auto/policy gates are insufficient by
        design. Only enforced when ``classification`` is explicitly set
        so pre-reconciliation fixtures (which leave it None) still pass.
        """
        if self.classification is Classification.ACTION and self.gate not in {
            Gate.HUMAN,
            Gate.JIT,
        }:
            raise ValueError(
                "Capability with classification=ACTION requires gate to be "
                "HUMAN or JIT (got gate="
                f"{self.gate.value}); see connector_build_requirements.md \u00a70."
            )
        return self
