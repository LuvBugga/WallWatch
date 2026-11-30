
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.integrations.supabase import get_supabase_client


logger = logging.getLogger(__name__)

router = APIRouter()


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
    version: str


class ReadinessResponse(BaseModel):
    status: Literal["ready"]
    database: Literal["connected"]


@router.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service="wallwatch-api",
        version="0.1.0",
    )


@router.get("/health/ready", response_model=ReadinessResponse)
def readiness_check() -> ReadinessResponse:
    try:
        get_supabase_client() \
            .table("profiles") \
            .select("id") \
            .limit(1) \
            .execute()

        return ReadinessResponse(
            status="ready",
            database="connected",
        )

    except Exception:
        logger.exception("Supabase readiness check failed")

        raise HTTPException(
            status_code=503,
            detail="Database connectivity unavailable",
        ) from None
