from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.deps import AuthenticatedDevice, require_device

router = APIRouter()


class DeviceIdentityResponse(BaseModel):
    id: str
    device_uid: str
    wall_id: str | None


@router.get("/me", response_model=DeviceIdentityResponse, summary="Verify device identity")
def get_my_device(
    device: AuthenticatedDevice = Depends(require_device),
) -> DeviceIdentityResponse:
    return DeviceIdentityResponse(
        id=device.id,
        device_uid=device.device_uid,
        wall_id=device.wall_id,
    )
