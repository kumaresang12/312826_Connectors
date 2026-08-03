"""Templates catalogue (``GET /v1/templates``).

Static, tenant-independent list of the cookiecutter templates shipped
with the ``cf`` CLI. The console shows them on the "SDK & CLI download"
page (Web_page.md §12) and links each entry to a scaffolding
walkthrough.

Backed by ``cf_cli.templates.iter_templates()`` so there is exactly
one source of truth: the CLI and the console see the same catalogue,
and adding a template under ``tools/cf/src/cf_cli/_templates/`` shows
up on both surfaces automatically.

The response deliberately hides ``Template.root`` (a
``Traversable``) — clients get names, descriptions, and variable
schemas, nothing that leaks the on-disk layout of the CLI package.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

router = APIRouter(prefix="/v1/templates", tags=["templates"])


class TemplateVariableOut(BaseModel):
    """One tunable variable of a template."""

    name: str
    help: str = ""
    default: str | None = None
    required: bool = Field(
        ...,
        description="True when the caller must supply a value (no default).",
    )


class TemplateOut(BaseModel):
    """One template catalogue entry."""

    name: str
    description: str
    variables: list[TemplateVariableOut] = Field(default_factory=list)


def _load_templates() -> list[TemplateOut]:
    """Load the shipped catalogue.

    Imported lazily so a bare :mod:`control_plane_api` install without
    ``cf-cli`` still boots (returns an empty catalogue instead of
    exploding). This keeps the console's "no templates configured"
    branch drivable in slim deployments.
    """

    try:
        from cf_cli.templates import iter_templates  # noqa: PLC0415
    except ImportError:  # pragma: no cover - only when cf-cli is uninstalled
        return []

    out: list[TemplateOut] = []
    for tpl in iter_templates():
        out.append(
            TemplateOut(
                name=tpl.name,
                description=tpl.description,
                variables=[
                    TemplateVariableOut(
                        name=v.name,
                        help=v.help,
                        default=v.default,
                        required=v.required,
                    )
                    for v in tpl.variables
                ],
            )
        )
    return out


@router.get(
    "",
    response_model=list[TemplateOut],
    summary="List starter templates shipped with the cf CLI.",
)
async def list_templates() -> list[TemplateOut]:
    """Static list; a cheap re-scan on every call is fine (5 templates)."""

    return _load_templates()


__all__ = ["TemplateOut", "TemplateVariableOut", "router"]
