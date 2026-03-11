"""
FastAPI application entry point
"""

import logging
from datetime import datetime
from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
import redis.asyncio as aioredis
import httpx

from reinvention_ai_connectors.api_endpoints import admin, catalog, events, invoke
from reinvention_ai_connectors.config import settings
from reinvention_ai_connectors.db_operations.database import AsyncSessionLocal
from reinvention_ai_connectors.data_models.catalog_models import Connector, Operation, TenantAllowlist, CatalogAudit, FilteringRule, TenantRegion
from reinvention_ai_connectors.data_models.audit_models import InvocationAudit, PolicyDecisionLog, TokenAccessAudit
from reinvention_ai_connectors.data_models import init_db

from contextlib import asynccontextmanager

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        # Startup logic
        init_db()
        logger.info("Database tables initialized successfully")
        yield
    except Exception as e:
        logger.warning(f"Database initialization warning: {e}")
        yield

app = FastAPI(
    title="Connectors API",
    version="1.0.0",
    description="Enterprise Integration Gateway for external system connectivity",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan
)


# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(invoke.router, prefix="/v1", tags=["Invocation"])
app.include_router(catalog.router, prefix="/v1/catalog", tags=["Catalog"])
app.include_router(admin.router, prefix="/v1", tags=["Admin"])
app.include_router(events.router, prefix="/v1/events", tags=["Events"])


@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "region": settings.REGION,
        "timestamp": datetime.now().isoformat(),
        "version": "1.0.0"
    }


async def check_database() -> bool:
    """Check PostgreSQL database connectivity"""
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
            return True
    except Exception as e:
        logger.error(f"Database health check failed: {e}")
        return False


async def check_redis() -> bool:
    """Check Redis connectivity"""
    try:
        redis_client = aioredis.from_url(
            settings.REDIS_URL,
            encoding="utf-8",
            decode_responses=True
        )
        await redis_client.ping()
        await redis_client.close()
        return True
    except Exception as e:
        logger.error(f"Redis health check failed: {e}")
        return False


async def check_vault() -> bool:
    """Check Vault connectivity"""
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(f"{settings.VAULT_URL}/v1/sys/health")
            return response.status_code in [200, 429, 472, 473]  # Vault health status codes
    except Exception as e:
        logger.warning(f"Vault health check failed: {e}")
        return False


async def check_opa() -> bool:
    """Check OPA connectivity"""
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(f"{settings.OPA_URL}/health")
            return response.status_code == 200
    except Exception as e:
        logger.warning(f"OPA health check failed: {e}")
        return False


@app.get("/health/ready")
async def readiness_check():
    """
    Readiness check endpoint for Kubernetes readiness probe
    
    Checks all critical dependencies:
    - PostgreSQL database
    - Redis cache
    - Vault (secrets management)
    - OPA (policy engine)
    
    **Returns:**
    - 200: Service is ready (all dependencies healthy)
    - 503: Service not ready (one or more dependencies unhealthy)
    
    **Use Cases:**
    - Kubernetes readiness probe
    - Load balancer health check
    - Deployment verification
    """
    # Check all dependencies
    dependencies = {
        "database": await check_database(),
        "redis": await check_redis(),
        "vault": await check_vault(),
        "opa": await check_opa(),
    }
    
    # Determine overall status
    all_healthy = all(dependencies.values())
    
    response_data = {
        "status": "ready" if all_healthy else "not_ready",
        "region": settings.REGION,
        "timestamp": datetime.now().isoformat(),
        "dependencies": dependencies
    }
    
    # Return 200 if healthy, 503 if not
    if all_healthy:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=response_data
        )
    else:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=response_data
        )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)

