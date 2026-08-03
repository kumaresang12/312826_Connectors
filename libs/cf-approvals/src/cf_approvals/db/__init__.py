"""SQL persistence for the approval plane.

Houses the Postgres/SQL sibling of :class:`cf_approvals.InMemoryApprovalStore`.
Everything here assumes SQLAlchemy is installed (the ``postgres`` extra
on ``cf-approvals``); ``import cf_approvals`` stays wire-free, so these
modules are imported lazily by the approvals service only when
``CF_APPROVALS_DATABASE_URL`` is configured.
"""
