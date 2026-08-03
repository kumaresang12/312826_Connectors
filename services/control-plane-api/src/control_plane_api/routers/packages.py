"""Package registration + version listing.

The upload endpoint accepts two content types:

- ``application/json`` — dry-run / catalog-only path used by tests and
  CI plans. Body is a `PackageUpload` with the manifest inline.
- ``multipart/form-data`` — the real publish path. The wheel bytes and
  an optional Sigstore bundle come in as file parts alongside a
  ``manifest`` JSON part (or an inline ``manifest`` form field). The
  wheel is inspected (`wheel.py`), the signature is verified
  (`signing.py`), and the artifact is persisted through `ArtifactStore`
  before the version row is written.

Everything else on this router is unchanged.
"""

from __future__ import annotations

import json

from cf_telemetry.metrics import WHEEL_GATE_REJECTIONS
from fastapi import APIRouter, HTTPException, Request, status
from pydantic import ValidationError

from control_plane_api import audit
from control_plane_api.artifacts import ArtifactStore, StoredArtifact
from control_plane_api.compat import IncompatibleVersionError, enforce
from control_plane_api.deps import (
    ArtifactDep,
    GraduationStoreDep,
    IdentityDep,
    RepoDep,
    VerifierDep,
)
from control_plane_api.graduation import (
    GraduationStore,
    ManifestScorecardMismatchError,
    assert_manifest_matches_graduations,
)
from control_plane_api.http_errors import NOT_FOUND, UPLOAD_RESPONSES
from control_plane_api.records import PackageRecord, PackageVersionRecord
from control_plane_api.repository import DuplicateError, Repository
from control_plane_api.schemas import (
    PackageOut,
    PackageUpload,
    PackageUploadResult,
    PackageVersionOut,
)
from control_plane_api.signing import SignatureRejected, SignatureVerdict, SignatureVerifier
from control_plane_api.wheel import (
    InvalidWheelError,
    ManifestMismatchError,
    assert_manifest_consistent,
    assert_wave_coherent,
    extract_connector_manifest,
    parse_wheel_filename,
)

router = APIRouter(prefix="/v1/packages", tags=["packages"])


async def _persist_version(
    *,
    repo: Repository,
    actor: str,
    body: PackageUpload,
    graduation_store: GraduationStore,
    wheel: StoredArtifact | None = None,
    wheel_filename: str | None = None,
    signature: StoredArtifact | None = None,
    verdict: SignatureVerdict | None = None,
) -> PackageUploadResult:
    """Shared tail of both upload paths.

    Runs the duplicate/compat checks, writes the version row, and
    records an audit entry. `wheel` is `None` on the JSON dry-run
    path; when supplied its sha256 wins over any client-declared hash
    in `body.wheel_sha256` because the store just computed it from the
    bytes we actually persisted.
    """

    manifest = body.manifest

    # Phase 14: reject publishes whose capability wave outruns the
    # latest approved scorecard for that (package, capability). Runs
    # first so a missing scorecard is the loudest failure mode; the
    # error message names the capability and tells the operator how
    # to fix it. Applied to BOTH the JSON dry-run path and the
    # multipart real-publish path -- the platform never grants a wave
    # without an approved graduation, regardless of upload transport.
    try:
        await assert_manifest_matches_graduations(manifest, graduation_store)
    except ManifestScorecardMismatchError as e:
        WHEEL_GATE_REJECTIONS.labels(
            service="control-plane-api", reason="scorecard_missing"
        ).inc()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e

    # Duplicate-version guard: reject before running the compat check
    # (which would otherwise raise `ValueError` on identical versions).
    if await repo.get_version(manifest.name, manifest.version) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"{manifest.name} {manifest.version} already exists",
        )

    # Ensure the parent Package row exists (or create it on first upload).
    await repo.upsert_package(
        PackageRecord(
            name=manifest.name,
            vendor=manifest.vendor,
            display_name=manifest.display_name,
        )
    )

    # Backward-compat check against the previous version, if any.
    prev = await repo.latest_version(manifest.name)
    breaking = False
    reasons: list[str] = []
    if prev is not None:
        try:
            report = enforce(prev.manifest, manifest)
        except IncompatibleVersionError as e:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e
        breaking = report.breaking
        reasons = list(report.breaking_reasons)

    record = PackageVersionRecord(
        package_name=manifest.name,
        version=manifest.version,
        manifest=manifest,
        wheel_sha256=(wheel.sha256 if wheel is not None else body.wheel_sha256),
        wheel_filename=wheel_filename,
        wheel_size=(wheel.size if wheel is not None else None),
        wheel_uri=(wheel.uri if wheel is not None else None),
        signature_bundle_uri=(signature.uri if signature is not None else None),
        signature_verified=(verdict.verified if verdict is not None else False),
        signature_verifier=(verdict.verifier if verdict is not None else None),
    )
    try:
        created = await repo.create_version(record)
    except DuplicateError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e

    await audit.record(
        repo,
        actor=actor,
        action="package.upload",
        resource_type="package_version",
        resource_id=f"{manifest.name}@{manifest.version}",
        detail={
            "breaking": breaking,
            "reasons": reasons,
            "wheel_uri": wheel.uri if wheel is not None else None,
            "signature_verified": verdict.verified if verdict is not None else False,
            "signature_verifier": verdict.verifier if verdict is not None else None,
        },
    )

    return PackageUploadResult(
        version=PackageVersionOut.model_validate(created),
        breaking=breaking,
        breaking_reasons=reasons,
    )


def _parse_manifest_part(raw: str | bytes) -> PackageUpload:
    """Turn a multipart ``manifest`` field into a `PackageUpload`.

    The client sends the manifest as a JSON blob (either as a file
    part or an inline form field). We accept both by decoding to text
    and re-validating through the same DTO the JSON path uses so the
    two branches share exactly one validator.
    """

    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as e:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="manifest form field must be UTF-8 JSON",
            ) from e
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"manifest form field is not valid JSON: {e.msg}",
        ) from e
    # Accept either the wrapped `{"manifest": {...}}` shape or a bare
    # `ConnectorPackage` dict for ergonomics from `curl` / the CLI.
    if isinstance(parsed, dict) and "manifest" in parsed:
        payload = parsed
    else:
        payload = {"manifest": parsed}
    try:
        return PackageUpload.model_validate(payload)
    except ValidationError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=e.errors()) from e


@router.post(
    "",
    response_model=PackageUploadResult,
    status_code=status.HTTP_201_CREATED,
    responses=UPLOAD_RESPONSES,
)
async def upload_package(
    request: Request,
    repo: RepoDep,
    actor: IdentityDep,
    store: ArtifactDep,
    verifier: VerifierDep,
    graduation_store: GraduationStoreDep,
) -> PackageUploadResult:
    """Upload a new connector package version.

    Dispatches on ``Content-Type``:

    - ``application/json`` — JSON dry-run (manifest only).
    - ``multipart/form-data`` — wheel + manifest + optional signature.
    """

    content_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip()

    if content_type == "multipart/form-data":
        return await _upload_multipart(
            request, repo, actor, store, verifier, graduation_store
        )

    # JSON path (default): validate the body as `PackageUpload` and
    # write the version row without any artifact bookkeeping.
    raw = await request.body()
    try:
        body = PackageUpload.model_validate_json(raw)
    except ValidationError as e:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=e.errors(),
        ) from e
    return await _persist_version(
        repo=repo, actor=actor, body=body, graduation_store=graduation_store
    )


async def _upload_multipart(
    request: Request,
    repo: Repository,
    actor: str,
    store: ArtifactStore,
    verifier: SignatureVerifier,
    graduation_store: GraduationStore,
) -> PackageUploadResult:
    form = await request.form()

    # --- manifest -------------------------------------------------------
    manifest_field = form.get("manifest")
    if manifest_field is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="multipart body must include a 'manifest' JSON part",
        )
    if hasattr(manifest_field, "read"):
        manifest_raw: str | bytes = await manifest_field.read()  # UploadFile
    else:
        manifest_raw = manifest_field  # inline string field
    body = _parse_manifest_part(manifest_raw)
    manifest = body.manifest

    # --- wheel ----------------------------------------------------------
    wheel_field = form.get("wheel")
    if wheel_field is None or not hasattr(wheel_field, "read"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="multipart body must include a 'wheel' file part",
        )
    wheel_filename = getattr(wheel_field, "filename", None) or ""
    try:
        parsed_name = parse_wheel_filename(wheel_filename)
    except InvalidWheelError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    wheel_bytes: bytes = await wheel_field.read()
    if not wheel_bytes:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="uploaded wheel is empty",
        )
    try:
        bundled_manifest = extract_connector_manifest(wheel_bytes)
    except InvalidWheelError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    try:
        assert_manifest_consistent(
            filename=parsed_name,
            declared=manifest,
            bundled=bundled_manifest,
        )
        # Phase 9: no capability may target a wave beyond its package's.
        assert_wave_coherent(manifest)
    except ManifestMismatchError as e:
        WHEEL_GATE_REJECTIONS.labels(
            service="control-plane-api", reason="manifest_mismatch"
        ).inc()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    # --- signature bundle (optional) -----------------------------------
    signature_bytes: bytes | None = None
    signature_filename: str | None = None
    signature_field = form.get("signature")
    if signature_field is not None and hasattr(signature_field, "read"):
        signature_bytes = await signature_field.read() or None
        signature_filename = getattr(signature_field, "filename", None)

    try:
        verdict = verifier.verify(wheel=wheel_bytes, bundle=signature_bytes)
    except SignatureRejected as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    # --- persist artifacts ----------------------------------------------
    stored_wheel = await store.put_wheel(
        package=manifest.name,
        version=manifest.version,
        filename=wheel_filename,
        data=wheel_bytes,
    )
    stored_sig = None
    if signature_bytes is not None:
        stored_sig = await store.put_signature(
            package=manifest.name,
            version=manifest.version,
            filename=signature_filename or f"{wheel_filename}.sigstore",
            data=signature_bytes,
        )

    return await _persist_version(
        repo=repo,
        actor=actor,
        body=body,
        graduation_store=graduation_store,
        wheel=stored_wheel,
        wheel_filename=wheel_filename,
        signature=stored_sig,
        verdict=verdict,
    )


@router.get("", response_model=list[PackageOut])
async def list_packages(repo: RepoDep) -> list[PackageRecord]:
    return await repo.list_packages()


@router.get("/{name}/versions", response_model=list[PackageVersionOut], responses=NOT_FOUND)
async def list_versions(name: str, repo: RepoDep) -> list[PackageVersionRecord]:
    if await repo.get_package(name) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="package not found")
    return await repo.list_versions(name)


# ---------------------------------------------------------------------------
# Lifecycle transitions (Phase 5.3)
# ---------------------------------------------------------------------------


from cf_core import PackageLifecycle  # noqa: E402
from fastapi import Response  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from control_plane_api.lifecycle import (  # noqa: E402
    IllegalLifecycleTransition,
    enforce_transition,
    is_deployable,
)


class LifecycleTransitionIn(BaseModel):
    """Request body for lifecycle transitions."""

    target: PackageLifecycle


class LifecycleTransitionOut(BaseModel):
    """Result of a successful transition."""

    package_name: str
    version: str
    previous: PackageLifecycle
    current: PackageLifecycle


@router.get(
    "/{name}/versions/{version}",
    response_model=PackageVersionOut,
    responses={
        **NOT_FOUND,
        410: {"description": "Version has been retired and is no longer deployable."},
    },
)
async def get_version(
    name: str,
    version: str,
    repo: RepoDep,
    response: Response,
) -> PackageVersionRecord:
    """Fetch one version.

    The response reflects the version's lifecycle:

    * ``RETIRED``   \u2192 410 Gone (blocks new deployments).
    * ``DEPRECATED`` \u2192 200 OK with ``Deprecation: true`` and
      ``Sunset`` (best-known sunset date; unknown = the version's row
      ``created_at`` + 90 days as a placeholder for the operator to
      override in an ADR-driven schedule).
    * anything else \u2192 200 OK with no extra headers.
    """
    record = await repo.get_version(name, version)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="version not found")
    if not is_deployable(record.lifecycle):
        raise HTTPException(
            status.HTTP_410_GONE,
            detail=(
                f"{name} {version} is retired and cannot back new deployments"
            ),
        )
    if record.lifecycle == PackageLifecycle.DEPRECATED:
        response.headers["Deprecation"] = "true"
    return record


@router.post(
    "/{name}/versions/{version}/lifecycle",
    response_model=LifecycleTransitionOut,
    responses={
        **NOT_FOUND,
        409: {"description": "Illegal lifecycle transition."},
    },
)
async def transition_lifecycle(
    name: str,
    version: str,
    body: LifecycleTransitionIn,
    repo: RepoDep,
    actor: IdentityDep,
    request: Request,
) -> LifecycleTransitionOut:
    """Move a version to a new lifecycle state.

    Enforces the state machine in ``control_plane_api.lifecycle``:
    only forward moves (plus the ``VERIFIED -> DRAFT`` rewind) are
    allowed, and ``RETIRED`` is terminal. Every accepted transition
    appends a ``package.lifecycle`` audit row and fans out to the
    optional event bus so external consumers see state changes.
    """
    record = await repo.get_version(name, version)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="version not found")

    previous = record.lifecycle
    try:
        enforce_transition(previous, body.target)
    except IllegalLifecycleTransition as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    updated = await repo.update_version_lifecycle(name, version, body.target)
    assert updated is not None  # get_version above already found it

    await audit.record(
        repo,
        actor=actor,
        action="package.lifecycle",
        resource_type="package.version",
        resource_id=f"{name}@{version}",
        detail={
            "previous": previous.value,
            "current": updated.lifecycle.value,
        },
        bus=request.app.state.event_bus,
    )
    return LifecycleTransitionOut(
        package_name=name,
        version=version,
        previous=previous,
        current=updated.lifecycle,
    )