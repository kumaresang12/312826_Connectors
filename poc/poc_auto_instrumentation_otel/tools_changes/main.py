"""
FastAPI application entry point
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from reinvention_ai_tools.backend.api_endpoints import (
    artifacts,
    lineage,
    admin,
    events,
)
from reinvention_ai_tools.config import settings
from reinvention_ai_tools.backend.db_operations.database import (
    engine,
    Base,
)
from reinvention_ai_tools.backend.data_models.artifact import (
    Artifact,
    ArtifactVersion,
)
from reinvention_ai_tools.backend.data_models.lineage import LineageRecord
from reinvention_ai_tools.backend.data_models.tenant import TenantSettings
from reinvention_ai_tools.backend.data_models.admin import ToolsRegistry

import logging

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


async def init_db():
    try:
        logger.info(
            f"Attempting to connect to database: {settings.DATABASE_URL.split('@')[-1]}"
        )
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info(
            "Database connection successful and tables created/verified."
        )
    except Exception as e:
        logger.exception(f"Database connection failed: {str(e)}")
        raise


app = FastAPI(
    title="Tools API",
    version="1.0.0",
    description="Multi-tenant MCP Tool Execution Platform",
    docs_url="/docs",
    redoc_url="/redoc",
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
app.include_router(
    artifacts.router, prefix="/v1/artifacts", tags=["Artifacts"]
)
# app.include_router(lineage.router, prefix="/v1/lineage", tags=["Lineage"])
app.include_router(admin.router, prefix="/v1/admin", tags=["Admin"])
# app.include_router(mcp.router, prefix="/v1/mcp", tags=["MCP"])
# app.include_router(events.router, prefix="/v1/events", tags=["Events"])


@app.on_event("startup")
async def on_startup():
    await init_db()


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "healthy", "region": settings.REGION}


@app.get("/health/ready")
async def readiness_check():
    """
    Readiness check endpoint

    NOTE: This is a dummy/stub endpoint for POC purposes only.
    All dependencies are hardcoded as True without performing actual checks.
    In production, implement real connectivity checks for DB, Redis, S3, etc.
    """
    return {
        "status": "ready",
        "dependencies": {
            "database": True,
            "redis": True,
            "s3": True,
            "opa": True,
            "vault": True,
            "kafka": True,
        },
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
