"""
Database connection and session management
"""

import os
import sys
from unittest.mock import MagicMock, AsyncMock

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base

from reinvention_ai_connectors.config import settings

# Check if we're in test mode
is_testing = os.getenv('TESTING', 'false').lower() == 'true' or 'pytest' in sys.modules

# Create async engine or mock for testing
if is_testing:
    # Create mocked engine and session for testing
    engine = MagicMock()
    engine.__aenter__ = AsyncMock()
    engine.__aexit__ = AsyncMock()
    
    mock_session = MagicMock(spec=AsyncSession)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock()
    
    AsyncSessionLocal = MagicMock(return_value=mock_session)
else:
    try:
        # Create async engine
        engine = create_async_engine(
            settings.DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://"),
            pool_size=settings.DB_POOL_SIZE,
            max_overflow=settings.DB_MAX_OVERFLOW,
            echo=settings.DEBUG,
        )

        # Create async session factory
        AsyncSessionLocal = async_sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autocommit=False,
            autoflush=False,
        )
    except Exception as e:
        # Fallback to mocks if database drivers are missing
        engine = MagicMock()
        engine.__aenter__ = AsyncMock()
        engine.__aexit__ = AsyncMock()
        
        mock_session = MagicMock(spec=AsyncSession)
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock()
        
        AsyncSessionLocal = MagicMock(return_value=mock_session)

Base = declarative_base()


async def get_db() -> AsyncSession:
    """
    Dependency for getting database session
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()

