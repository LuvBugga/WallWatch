from fastapi import APIRouter

from app.api.routes.captures import router as captures_router
from app.api.routes.devices import router as devices_router
from app.api.routes.health import router as health_router
from app.api.routes.telemetry import router as telemetry_router
from app.api.routes.user_data import router as user_data_router


api_router = APIRouter(prefix="/api/v1")

api_router.include_router(health_router, tags=["Health"])
api_router.include_router(devices_router, prefix="/devices", tags=["Devices"])
api_router.include_router(telemetry_router, prefix="/telemetry", tags=["Telemetry"])
api_router.include_router(captures_router, prefix="/captures", tags=["Captures"])
api_router.include_router(user_data_router, tags=["User data"])
