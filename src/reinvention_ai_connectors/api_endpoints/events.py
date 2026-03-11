"""
Events API endpoints (AsyncAPI)
"""

from fastapi import APIRouter, Depends, HTTPException, status
from typing import List

from reinvention_ai_connectors.services.events_service import EventsService
from reinvention_ai_connectors.services.auth_service import get_current_tenant

router = APIRouter()


@router.get("/", status_code=status.HTTP_200_OK)
async def list_events(
    tenant_id: str = Depends(get_current_tenant),
):
    """
    List available event types (for AsyncAPI documentation)
    """
    # TODO: Implement event listing logic
    # This is for AsyncAPI documentation, actual events are published via Kafka
    events_service = EventsService()
    
    try:
        events = await events_service.list_event_types(tenant_id)
        return events
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )

