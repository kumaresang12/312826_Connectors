"""cf-auth — OAuth 2.1 token verification + broker protocols.

Phase 8 lands the token-verification surface used by the northbound MCP
server. Phase 10 will add the ``AuthBroker`` engines (oauth2 client
credentials, aws_iam_sts, vault_dynamic, api_key) — the module namespace
already reserves those names so callers can start importing from
``cf_auth`` today without breaking later.

Import policy:

- ``cf_auth`` (this module) never imports ``python-jose`` at top level;
  the OIDC verifier lazy-imports it so the ``[oidc]`` extra stays
  optional.
- The default export set is safe to import in any environment.
"""

from __future__ import annotations

from cf_auth.errors import (
    AudienceMismatchError,
    ExpiredTokenError,
    InvalidTokenError,
    IssuerMismatchError,
    ScopeInsufficientError,
    TokenVerificationError,
)
from cf_auth.principal import VerifiedPrincipal
from cf_auth.verifier import (
    AllowAllVerifier,
    KeycloakOIDCVerifier,
    KeycloakRealmConfig,
    TokenVerifier,
)

__all__ = [
    "AllowAllVerifier",
    "AudienceMismatchError",
    "ExpiredTokenError",
    "InvalidTokenError",
    "IssuerMismatchError",
    "KeycloakOIDCVerifier",
    "KeycloakRealmConfig",
    "ScopeInsufficientError",
    "TokenVerificationError",
    "TokenVerifier",
    "VerifiedPrincipal",
]

# ---------------------------------------------------------------------------
# Phase 10 — auth-broker plane
# ---------------------------------------------------------------------------

from cf_auth.broker import (
    AuthBroker,
    BrokeredCredential,
    CredentialKind,
    MintRequest,
)
from cf_auth.errors import (
    AuthBrokerError,
    BrokerUnavailableError,
    CredentialMintError,
    LeaseRevokedError,
    ProfileNotSupportedError,
)
from cf_auth.inmemory_broker import InMemoryAuthBroker
from cf_auth.resolver import BrokerBackedSecretResolver
from cf_auth.vault_broker import (
    StaticTokenProvider,
    VaultAuthBroker,
    VaultURIError,
    parse_engine_uri,
    parse_kv_uri,
)

__all__ += [
    "AuthBroker",
    "AuthBrokerError",
    "BrokerBackedSecretResolver",
    "BrokerUnavailableError",
    "BrokeredCredential",
    "CredentialKind",
    "CredentialMintError",
    "InMemoryAuthBroker",
    "LeaseRevokedError",
    "MintRequest",
    "ProfileNotSupportedError",
    "StaticTokenProvider",
    "VaultAuthBroker",
    "VaultURIError",
    "parse_engine_uri",
    "parse_kv_uri",
]
