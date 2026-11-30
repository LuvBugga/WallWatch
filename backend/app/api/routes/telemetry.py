import logging

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import AuthenticatedDevice, require_device
from app.integrations.supabase import get_supabase_client
from app.schemas.telemetry import TelemetryCreate, TelemetryResponse

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post(
    "",
    response_model=TelemetryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit device sensor telemetry",
)
def ingest_telemetry(
    payload: TelemetryCreate,
    device: AuthenticatedDevice = Depends(require_device),
) -> TelemetryResponse:
    """Persist one sensor sample. Retries with the same event ID are idempotent."""
    row = payload.model_dump(mode="json")
    row["device_id"] = device.id
    row["wall_id"] = device.wall_id

    try:
        client = get_supabase_client()
        result = (
            client.table("sensor_readings")
            .upsert(
                row,
                on_conflict="device_id,device_event_id",
                ignore_duplicates=True,
            )
            .select("id,received_at")
            .execute()
        )

        if result.data:
            saved = result.data[0]
            return TelemetryResponse(
                status="accepted",
                reading_id=int(saved["id"]),
                received_at=saved["received_at"],
            )

        # An ignored conflict means this event was already persisted.
        existing_result = (
            client.table("sensor_readings")
            .select("id,received_at")
            .eq("device_id", device.id)
            .eq("device_event_id", str(payload.device_event_id))
            .limit(1)
            .execute()
        )
        existing_rows = existing_result.data or []
        if not existing_rows:
            raise RuntimeError("Upsert returned no row and the idempotency record was not found")

        existing = existing_rows[0]
        return TelemetryResponse(
            status="duplicate",
            reading_id=int(existing["id"]),
            received_at=existing["received_at"],
        )

    except Exception:
        logger.exception("Telemetry ingestion failed for device %s", device.device_uid)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry could not be stored; retry with the same device_event_id",
        ) from None
