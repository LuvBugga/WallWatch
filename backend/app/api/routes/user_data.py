from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import AuthenticatedUser, require_user
from app.core.config import get_settings
from app.integrations.supabase import get_supabase_client
from app.schemas.inspections import (
    CaptureUserDetail,
    ArtifactAccessResponse,
    ImageAccessResponse,
    InspectionDetail,
    InspectionListResponse,
    InspectionSummary,
    RecordsPage,
)
_PUBLIC_CAPTURE_COLUMNS = (
    "id,device_id,wall_id,captured_at_device,received_at,upload_status,image_mime_type,"
    "image_size_bytes,image_width,image_height"
)

logger = logging.getLogger(__name__)
router = APIRouter()

_INSPECTION_COLUMNS = (
    "id,capture_id,status,model_name,model_version,confidence_threshold,"
    "inference_device,summary,error_code,error_message,started_at,completed_at,created_at,updated_at"
)
_CAPTURE_COLUMNS = (
    "id,device_id,wall_id,captured_at_device,received_at,storage_bucket,upload_status,"
    "image_path,image_mime_type,image_size_bytes,image_width,image_height"
)

_PRIVATE_SUMMARY_KEYS = {
    "artifact_paths",
    "image_path",
    "storage_path",
    "access_token",
    "refresh_token",
    "service_role_key",
}


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Resource not found")


def _public_inspection(row: dict[str, Any]) -> InspectionSummary:
    public_row = dict(row)
    summary = public_row.get("summary") or {}

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: clean(item)
                for key, item in value.items()
                if (
                    str(key).lower() not in _PRIVATE_SUMMARY_KEYS
                    and "path" not in str(key).lower()
                    and "token" not in str(key).lower()
                    and "secret" not in str(key).lower()
                )
            }
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    public_row["summary"] = clean(summary) if isinstance(summary, dict) else {}
    if public_row.get("status") == "failed":
        public_row["error_message"] = "Processing failed; see the inspection error code."
    return InspectionSummary.model_validate(public_row)


def _require_owned_wall(client: Any, wall_id: str, user_id: str) -> dict[str, Any]:
    walls = (
        client.table("walls")
        .select("id,asset_id,name")
        .eq("id", wall_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    if not walls:
        raise _not_found()
    assets = (
        client.table("assets")
        .select("id,owner_id")
        .eq("id", walls[0]["asset_id"])
        .eq("owner_id", user_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    if not assets:
        raise _not_found()
    return walls[0]


def _owned_capture(client: Any, capture_id: str, user_id: str) -> dict[str, Any]:
    rows = (
        client.table("captures")
        .select(_CAPTURE_COLUMNS)
        .eq("id", capture_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    if not rows or not rows[0].get("wall_id"):
        raise _not_found()
    _require_owned_wall(client, str(rows[0]["wall_id"]), user_id)
    return rows[0]


def _owned_asset(client: Any, asset_id: str, user_id: str) -> dict[str, Any]:
    rows = (
        client.table("assets")
        .select("id,name,description,address,timezone,archived_at,created_at,updated_at")
        .eq("id", asset_id)
        .eq("owner_id", user_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    if not rows:
        raise _not_found()
    return rows[0]


def _owned_capture_ids(client: Any, user_id: str, wall_id: UUID | None) -> list[str]:
    if wall_id is not None:
        _require_owned_wall(client, str(wall_id), user_id)
        walls = [str(wall_id)]
    else:
        assets = (
            client.table("assets")
            .select("id")
            .eq("owner_id", user_id)
            .is_("archived_at", "null")
            .execute()
            .data
            or []
        )
        asset_ids = [str(row["id"]) for row in assets]
        if not asset_ids:
            return []
        wall_rows = (
            client.table("walls")
            .select("id")
            .in_("asset_id", asset_ids)
            .is_("archived_at", "null")
            .execute()
            .data
            or []
        )
        walls = [str(row["id"]) for row in wall_rows]
    if not walls:
        return []
    captures = (
        client.table("captures")
        .select("id")
        .in_("wall_id", walls)
        .execute()
        .data
        or []
    )
    return [str(row["id"]) for row in captures]


def _records_page(rows: list[dict[str, Any]], limit: int, offset: int) -> RecordsPage:
    return RecordsPage(
        items=rows,
        limit=limit,
        offset=offset,
        next_offset=offset + len(rows) if len(rows) == limit else None,
    )


def _validate_range(from_time: datetime | None, to_time: datetime | None) -> None:
    for name, value in (("from", from_time), ("to", to_time)):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise HTTPException(status_code=422, detail=f"{name} must include a timezone offset")
    if from_time is not None and to_time is not None and from_time >= to_time:
        raise HTTPException(status_code=422, detail="from must be earlier than to")


@router.get("/auth/me", summary="Return the authenticated PWA user")
def get_user_profile(user: AuthenticatedUser = Depends(require_user)) -> dict[str, str]:
    return {"user_id": user.id}


@router.get("/assets", response_model=RecordsPage)
def list_assets(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    user: AuthenticatedUser = Depends(require_user),
) -> RecordsPage:
    rows = (
        get_supabase_client()
        .table("assets")
        .select("id,name,description,address,timezone,archived_at,created_at,updated_at")
        .eq("owner_id", user.id)
        .is_("archived_at", "null")
        .order("created_at", desc=True)
        .range(offset, offset + limit - 1)
        .execute()
        .data
        or []
    )
    return _records_page(rows, limit, offset)


@router.get("/assets/{asset_id}")
def get_asset(asset_id: UUID, user: AuthenticatedUser = Depends(require_user)) -> dict[str, Any]:
    return _owned_asset(get_supabase_client(), str(asset_id), user.id)


@router.get("/assets/{asset_id}/walls", response_model=RecordsPage)
def list_asset_walls(
    asset_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    user: AuthenticatedUser = Depends(require_user),
) -> RecordsPage:
    client = get_supabase_client()
    _owned_asset(client, str(asset_id), user.id)
    rows = (
        client.table("walls")
        .select("id,asset_id,name,location_description,orientation,archived_at,created_at,updated_at")
        .eq("asset_id", str(asset_id))
        .is_("archived_at", "null")
        .order("created_at", desc=True)
        .range(offset, offset + limit - 1)
        .execute()
        .data
        or []
    )
    return _records_page(rows, limit, offset)


@router.get("/walls/{wall_id}")
def get_wall(wall_id: UUID, user: AuthenticatedUser = Depends(require_user)) -> dict[str, Any]:
    wall = _require_owned_wall(get_supabase_client(), str(wall_id), user.id)
    return wall


@router.get("/walls/{wall_id}/devices", response_model=RecordsPage)
def list_wall_devices(
    wall_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    user: AuthenticatedUser = Depends(require_user),
) -> RecordsPage:
    client = get_supabase_client()
    _require_owned_wall(client, str(wall_id), user.id)
    rows = (
        client.table("devices")
        .select("id,device_uid,wall_id,display_name,hardware_model,firmware_version,status,last_seen_at,created_at")
        .eq("wall_id", str(wall_id))
        .order("created_at", desc=True)
        .range(offset, offset + limit - 1)
        .execute()
        .data
        or []
    )
    return _records_page(rows, limit, offset)


@router.get("/walls/{wall_id}/sensor-readings", response_model=RecordsPage)
def list_wall_sensor_readings(
    wall_id: UUID,
    from_time: datetime | None = Query(default=None, alias="from"),
    to_time: datetime | None = Query(default=None, alias="to"),
    device_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    user: AuthenticatedUser = Depends(require_user),
) -> RecordsPage:
    _validate_range(from_time, to_time)
    client = get_supabase_client()
    _require_owned_wall(client, str(wall_id), user.id)
    query = (
        client.table("sensor_readings")
        .select(
            "id,device_id,wall_id,device_event_id,reported_at,received_at,firmware_version,"
            "dht22_status,dht22_measured_at,temperature_c,humidity_percent,mpu6050_status,"
            "mpu6050_measured_at,accel_x_mps2,accel_y_mps2,accel_z_mps2,"
            "gyro_x_rad_s,gyro_y_rad_s,gyro_z_rad_s,metadata"
        )
        .eq("wall_id", str(wall_id))
    )
    if from_time:
        query = query.gte("received_at", from_time.isoformat())
    if to_time:
        query = query.lt("received_at", to_time.isoformat())
    if device_id:
        query = query.eq("device_id", str(device_id))
    rows = query.order("received_at", desc=True).range(offset, offset + limit - 1).execute().data or []
    return _records_page(rows, limit, offset)


@router.get("/walls/{wall_id}/captures", response_model=RecordsPage)
def list_wall_captures(
    wall_id: UUID,
    from_time: datetime | None = Query(default=None, alias="from"),
    to_time: datetime | None = Query(default=None, alias="to"),
    upload_status: Literal["awaiting_upload", "uploaded", "upload_failed"] | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    user: AuthenticatedUser = Depends(require_user),
) -> RecordsPage:
    _validate_range(from_time, to_time)
    client = get_supabase_client()
    _require_owned_wall(client, str(wall_id), user.id)
    query = client.table("captures").select(_PUBLIC_CAPTURE_COLUMNS).eq("wall_id", str(wall_id))
    if from_time:
        query = query.gte("received_at", from_time.isoformat())
    if to_time:
        query = query.lt("received_at", to_time.isoformat())
    if upload_status:
        query = query.eq("upload_status", upload_status)
    rows = query.order("received_at", desc=True).range(offset, offset + limit - 1).execute().data or []
    capture_ids = [str(row["id"]) for row in rows]
    jobs = (
        client.table("processing_jobs")
        .select("capture_id,status")
        .in_("capture_id", capture_ids)
        .execute()
        .data
        or []
    ) if capture_ids else []
    status_by_capture = {row["capture_id"]: row["status"] for row in jobs}
    for row in rows:
        row["processing_status"] = status_by_capture.get(str(row["id"]))
    return _records_page(rows, limit, offset)


@router.get("/inspections", response_model=InspectionListResponse)
def list_inspections(
    wall_id: UUID | None = None,
    status: Literal["pending", "processing", "completed", "failed"] | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    user: AuthenticatedUser = Depends(require_user),
) -> InspectionListResponse:
    client = get_supabase_client()
    capture_ids = _owned_capture_ids(client, user.id, wall_id)
    if not capture_ids:
        return InspectionListResponse(items=[], limit=limit, offset=offset, next_offset=None)

    query = (
        client.table("inspections")
        .select(_INSPECTION_COLUMNS)
        .in_("capture_id", capture_ids)
    )
    if status:
        query = query.eq("status", status)
    rows = query.order("created_at", desc=True).range(offset, offset + limit - 1).execute().data or []
    items = [_public_inspection(row) for row in rows]
    next_offset = offset + len(items) if len(items) == limit else None
    return InspectionListResponse(items=items, limit=limit, offset=offset, next_offset=next_offset)


@router.get("/inspections/{inspection_id}", response_model=InspectionDetail)
def get_inspection(
    inspection_id: UUID,
    user: AuthenticatedUser = Depends(require_user),
) -> InspectionDetail:
    client = get_supabase_client()
    rows = (
        client.table("inspections")
        .select(_INSPECTION_COLUMNS)
        .eq("id", str(inspection_id))
        .limit(1)
        .execute()
        .data
        or []
    )
    if not rows:
        raise _not_found()
    capture = _owned_capture(client, str(rows[0]["capture_id"]), user.id)
    measurements = (
        client.table("crack_measurements")
        .select("id,class_id,class_name,confidence,geometry,metrics")
        .eq("inspection_id", str(inspection_id))
        .order("id")
        .limit(500)
        .execute()
        .data
        or []
    )
    return InspectionDetail(
        **_public_inspection(rows[0]).model_dump(),
        capture={key: capture.get(key) for key in (
            "id", "device_id", "wall_id", "captured_at_device", "received_at",
            "upload_status", "image_mime_type", "image_size_bytes", "image_width", "image_height",
        )},
        detections=measurements,
    )


@router.get("/inspections/{inspection_id}/detections", response_model=RecordsPage)
def list_inspection_detections(
    inspection_id: UUID,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    user: AuthenticatedUser = Depends(require_user),
) -> RecordsPage:
    client = get_supabase_client()
    inspections = (
        client.table("inspections")
        .select("capture_id")
        .eq("id", str(inspection_id))
        .limit(1)
        .execute()
        .data
        or []
    )
    if not inspections:
        raise _not_found()
    _owned_capture(client, str(inspections[0]["capture_id"]), user.id)
    rows = (
        client.table("crack_measurements")
        .select("id,class_id,class_name,confidence,geometry,metrics,created_at")
        .eq("inspection_id", str(inspection_id))
        .order("id")
        .range(offset, offset + limit - 1)
        .execute()
        .data
        or []
    )
    return _records_page(rows, limit, offset)


@router.get("/captures/{capture_id}", response_model=CaptureUserDetail)
def get_capture_status(
    capture_id: UUID,
    user: AuthenticatedUser = Depends(require_user),
) -> CaptureUserDetail:
    client = get_supabase_client()
    capture = _owned_capture(client, str(capture_id), user.id)
    jobs = (
        client.table("processing_jobs")
        .select("status")
        .eq("capture_id", str(capture_id))
        .eq("job_type", "crack_detection")
        .limit(1)
        .execute()
        .data
        or []
    )
    inspections = (
        client.table("inspections")
        .select(_INSPECTION_COLUMNS)
        .eq("capture_id", str(capture_id))
        .limit(1)
        .execute()
        .data
        or []
    )
    return CaptureUserDetail(
        **{key: capture.get(key) for key in (
            "id", "device_id", "wall_id", "captured_at_device", "received_at", "storage_bucket",
            "upload_status", "image_mime_type", "image_size_bytes", "image_width", "image_height",
        )},
        processing_status=jobs[0]["status"] if jobs else None,
        inspection=_public_inspection(inspections[0]) if inspections else None,
    )


@router.get("/captures/{capture_id}/image", response_model=ImageAccessResponse)
def get_capture_image_url(
    capture_id: UUID,
    user: AuthenticatedUser = Depends(require_user),
) -> ImageAccessResponse:
    client = get_supabase_client()
    capture = _owned_capture(client, str(capture_id), user.id)
    path = capture.get("image_path")
    if capture.get("upload_status") != "uploaded" or not path:
        raise HTTPException(status_code=409, detail="Capture image is not available yet")

    ttl = 60
    try:
        result = client.storage.from_(capture["storage_bucket"]).create_signed_url(path, ttl)
        signed = result.get("signedURL") or result.get("signedUrl")
        if not signed:
            raise RuntimeError("Storage returned no signed URL")
        if not signed.startswith("http://") and not signed.startswith("https://"):
            base = str(get_settings().supabase_url).rstrip("/") + "/storage/v1"
            signed = base + (signed if signed.startswith("/") else "/" + signed)
        return ImageAccessResponse(capture_id=capture_id, image_url=signed, expires_in_seconds=ttl)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Could not create capture image access URL", extra={"capture_id": str(capture_id)})
        raise HTTPException(status_code=503, detail="Image access is temporarily unavailable") from None


@router.get("/inspections/{inspection_id}/overlay", response_model=ArtifactAccessResponse)
def get_inspection_overlay_url(
    inspection_id: UUID,
    user: AuthenticatedUser = Depends(require_user),
) -> ArtifactAccessResponse:
    """Return a short-lived signed URL for the worker's annotated JPEG."""
    client = get_supabase_client()
    rows = (
        client.table("inspections")
        .select("id,capture_id,status,summary")
        .eq("id", str(inspection_id))
        .limit(1)
        .execute()
        .data
        or []
    )
    if not rows:
        raise _not_found()
    inspection = rows[0]
    capture = _owned_capture(client, str(inspection["capture_id"]), user.id)
    if inspection.get("status") != "completed":
        raise HTTPException(status_code=409, detail="Inspection overlay is not available until processing completes")

    artifact_name = "overlay.jpg"
    path = (
        f"devices/{capture['device_id']}/captures/{inspection['capture_id']}/"
        f"inspections/{inspection_id}/{artifact_name}"
    )
    summary_paths = (inspection.get("summary") or {}).get("artifact_paths", [])
    if path not in summary_paths:
        raise HTTPException(status_code=404, detail="Inspection overlay is not available")

    ttl = 60
    try:
        result = client.storage.from_(capture["storage_bucket"]).create_signed_url(path, ttl)
        signed = result.get("signedURL") or result.get("signedUrl")
        if not signed:
            raise RuntimeError("Storage returned no signed URL")
        if not signed.startswith(("http://", "https://")):
            base = str(get_settings().supabase_url).rstrip("/") + "/storage/v1"
            signed = base + (signed if signed.startswith("/") else "/" + signed)
        return ArtifactAccessResponse(
            inspection_id=inspection_id,
            artifact_name=artifact_name,
            image_url=signed,
            expires_in_seconds=ttl,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Could not create inspection overlay URL", extra={"inspection_id": str(inspection_id)})
        raise HTTPException(status_code=503, detail="Inspection overlay access is temporarily unavailable") from None
