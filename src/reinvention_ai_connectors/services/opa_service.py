"""
OPA service - Policy evaluation using Open Policy Agent
"""
import logging
import uuid
from typing import NamedTuple, Optional

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from reinvention_ai_connectors.schemas.invoke import InvokeRequest
from reinvention_ai_connectors.db_operations.catalog_db import CatalogDB

from reinvention_ai_connectors.config import settings

logger = logging.getLogger(__name__)

opa_policy_path = settings.OPA_POLICY_DECISION_PATH


class PolicyDecision(NamedTuple):
    allowed: bool
    decision_id: str
    reason: Optional[str] = None


class OPAService:
    """Client for OPA server policy evaluation."""

    def __init__(
        self,
        db: Optional[AsyncSession] = None,
        *,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
    ):
        self.db = db
        self.base_url = (base_url or settings.OPA_URL).rstrip("/")
        self.timeout = timeout if timeout is not None else float(settings.OPA_TIMEOUT)
        self.catalog_db = CatalogDB(db) if db is not None else None

    def _data_url(self, path: str) -> str:
        """Build OPA Data API URL for a policy path (e.g. connectors/allowlist)."""
        return f"{self.base_url}/v1/data/{path}"

    async def evaluate_policy(
        self,
        request: InvokeRequest,
        tenant_id: str,
    ) -> PolicyDecision:
        """
        Evaluate allowlist policy by calling the OPA server Data API.

        Policies are defined and loaded in the OPA server. This client only
        sends input and reads the result.
        """
        decision_id = str(uuid.uuid4())
        opa_input = {}

        tenant_quota = None
        usage_count = None

        if self.catalog_db is not None:
            tenant_quota = await self.catalog_db.get_tenant_quota(
                tenant_id, request.connector_id, request.connector_version
            )
            logger.info(f"Tenant quota fetched: {tenant_quota}")

            usage_count = await self.catalog_db.get_invocation_count(
                tenant_id, request.connector_id, request.connector_version, request.operation
            )
            logger.info(f"Usage count received: {usage_count}")
        else:
            logger.debug("CatalogDB not configured for OPAService; skipping quota and usage lookups")

        if tenant_id is not None:
            opa_input["tenant_id"] = tenant_id
        if request.operation is not None:
            opa_input["operation"] = request.operation
        if request.region is not None:
            opa_input["region"] = request.region
        if tenant_quota is not None:
            opa_input["quota"] = tenant_quota
        if usage_count is not None:
            opa_input["usage_count"] = usage_count
        
        
        # opa_input = {
        #     "tenant_id": tenant_id,
        #     "operation": request.operation,
        #     "region": request.region,
        # }
        payload = {"input": opa_input}
        url = self._data_url(opa_policy_path)

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(url, json=payload)

            response.raise_for_status()
            data = response.json()

            result = data.get("result")
            logger.info(f"OPA result received: {result}")

            if result is None:
                raise RuntimeError("OPA returned no result")

            allowed = bool(result.get("allow", False))
            reason = result.get("reason")

            logger.info(f"Policy decision allowed: {allowed}")
            logger.info(f"Policy decision reason: {reason}")

            return PolicyDecision(
                allowed=allowed,
                decision_id=decision_id,
                reason=reason,
            )

        # Retryable network/timeout errors
        except (httpx.TimeoutException, httpx.ConnectError) as e:
            msg = f"Retryable OPA error ({self.base_url}): {e}"
            logger.warning(msg)  # warning instead of error to indicate retry
            raise  # re-raise for retry logic outside

        # Non-retryable HTTP errors (like 4xx or 5xx)
        except httpx.HTTPStatusError as e:
            msg = f"OPA server returned error {e.response.status_code}: {e.response.text}"
            logger.error(msg)
            return PolicyDecision(False, decision_id, msg)

        # Any other unexpected error (non-retryable)
        except Exception as e:
            logger.exception("Unexpected OPA error")
            return PolicyDecision(False, decision_id, f"OPA error: {str(e)}")
