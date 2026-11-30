from __future__ import annotations

import hashlib
import io
import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from PIL import Image, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

from app.api.deps import AuthenticatedDevice, require_device
from app.integrations.supabase import get_supabase_client
from app.schemas.captures import (
    CaptureCreate,
    CaptureRegistrationResponse,
    CaptureUploadResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter()

IMAGE_BUCKET = "wallwatch-images"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_DIMENSION = 25_000


_CAPTURE_COLUMNS = (
    "id,device_id,storage_bucket,upload_status,image_path,image_size_bytes,"
    "image_width,image_height,image_sha256,received_at"
)


def _find_capture(client: Any, device_id: str, capture_id: UUID) -> dict[str, Any] | None:
    result = (
        client.table("captures")
        .select(_CAPTURE_COLUMNS)
        .eq("id", str(capture_id))
        .eq("device_id", device_id)
        .limit(1)
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def _find_by_device_capture_id(
    client: Any, device_id: str, device_capture_id: UUID
) -> dict[str, Any] | None:
    result = (
        client.table("captures")
        .select("id,upload_status,received_at")
        .eq("device_id", device_id)
        .eq("device_capture_id", str(device_capture_id))
        .limit(1)
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def _registration_response(
    row: dict[str, Any], created: bool
) -> CaptureRegistrationResponse:
    return CaptureRegistrationResponse(
        capture_id=row["id"],
        status="created" if created else "existing",
        upload_status=row["upload_status"],
        received_at=row["received_at"],
    )


@router.post(
    "",
    response_model=CaptureRegistrationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new camera capture",
    description=(
        "Register a capture before uploading its JPEG. Reuse the same "
        "device_capture_id when retrying this request."
    ),
)
def register_capture(
    payload: CaptureCreate,
    response: Response,
    device: AuthenticatedDevice = Depends(require_device),
) -> CaptureRegistrationResponse:
    try:
        client = get_supabase_client()
        existing = _find_by_device_capture_id(
            client, device.id, payload.device_capture_id
        )
        if existing:
            response.status_code = status.HTTP_200_OK
            return _registration_response(existing, created=False)

        insert_payload = {
            "device_id": device.id,
            "wall_id": device.wall_id,
            "device_capture_id": str(payload.device_capture_id),
            "captured_at_device": (
                payload.captured_at_device.isoformat()
                if payload.captured_at_device is not None
                else None
            ),
            "storage_bucket": IMAGE_BUCKET,
            "upload_status": "awaiting_upload",
        }

        try:
            inserted = (
                client.table("captures")
                .insert(insert_payload)
                .select("id,upload_status,received_at")
                .execute()
            )
            rows = inserted.data or []
            if rows:
                return _registration_response(rows[0], created=True)
        except Exception:
            # A simultaneous retry may have won the unique constraint.
            # Re-read by the device-scoped idempotency key before failing.
            existing = _find_by_device_capture_id(
                client, device.id, payload.device_capture_id
            )
            if existing:
                response.status_code = status.HTTP_200_OK
                return _registration_response(existing, created=False)
            raise

        raise RuntimeError("Capture insert returned no row")

    except HTTPException:
        raise
    except Exception:
        logger.exception("Capture registration failed for device %s", device.device_uid)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Capture could not be registered; retry with the same device_capture_id",
        ) from None


def _inspect_jpeg(image_bytes: bytes) -> tuple[int, int]:
    """Verify JPEG encoding and enforce the same limits as PostgreSQL/Storage."""
    if not image_bytes:
        raise HTTPException(status_code=400, detail="JPEG body is empty")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="JPEG exceeds the 10 MiB upload limit")

    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            if image.format != "JPEG":
                raise HTTPException(
                    status_code=415,
                    detail="Only JPEG images are accepted",
                )
            width, height = image.size
            if (
                width < 1
                or height < 1
                or width > MAX_IMAGE_DIMENSION
                or height > MAX_IMAGE_DIMENSION
                or width * height > MAX_IMAGE_PIXELS
            ):
                raise HTTPException(
                    status_code=413,
                    detail="JPEG dimensions exceed the 25-megapixel limit",
                )
            image.verify()

        # verify() checks file structure; load() also exercises the decoder.
        with Image.open(io.BytesIO(image_bytes)) as image:
            image.load()

        return width, height

    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(
            status_code=422,
            detail="JPEG is malformed or cannot be decoded",
        ) from None


def _extract_job_row(data: Any) -> dict[str, Any]:
    if isinstance(data, list) and data:
        row = data[0]
    elif isinstance(data, dict):
        row = data
    else:
        raise RuntimeError("enqueue_capture_processing returned no job row")

    if not isinstance(row, dict) or not row.get("id") or not row.get("status"):
        raise RuntimeError("enqueue_capture_processing returned an invalid job row")
    return row


def _enqueue_capture(client: Any, capture_id: UUID) -> tuple[UUID, str]:
    result = client.rpc(
        "enqueue_capture_processing",
        {"p_capture_id": str(capture_id)},
    ).execute()
    row = _extract_job_row(result.data)
    return UUID(str(row["id"])), str(row["status"])


def _persist_capture_image(
    *,
    capture_id: UUID,
    device: AuthenticatedDevice,
    image_bytes: bytes,
    image_width: int,
    image_height: int,
    image_sha256: str,
) -> CaptureUploadResponse:
    client = get_supabase_client()

    capture = _find_capture(client, device.id, capture_id)
    if capture is None:
        raise HTTPException(
            status_code=404,
            detail="Capture not found for this authenticated device",
        )

    if capture.get("storage_bucket") != IMAGE_BUCKET:
        raise HTTPException(
            status_code=409,
            detail="Capture is configured for an unexpected Storage bucket",
        )

    current_status = capture["upload_status"]
    if current_status == "uploaded":
        if capture.get("image_sha256") != image_sha256:
            raise HTTPException(
                status_code=409,
                detail="Capture is already uploaded with different image content",
            )

        # Also repairs the case where image metadata was committed but the
        # enqueue RPC failed or its response was lost.
        try:
            job_id, job_status = _enqueue_capture(client, capture_id)
        except Exception:
            logger.exception("Could not enqueue already-uploaded capture %s", capture_id)
            raise HTTPException(
                status_code=503,
                detail="Image is stored, but AI processing could not be queued; retry the same upload",
            ) from None

        return CaptureUploadResponse(
            capture_id=capture_id,
            status="duplicate",
            upload_status="uploaded",
            image_mime_type="image/jpeg",
            image_size_bytes=len(image_bytes),
            image_width=image_width,
            image_height=image_height,
            image_sha256=image_sha256,
            processing_job_id=job_id,
            processing_status=job_status,
        )

    # A content-addressed path makes retries idempotent. If a previous
    # attempt stored the object but failed before the database update, this
    # retry uploads to the same object path.
    object_path = (
        f"devices/{device.id}/captures/{capture_id}/{image_sha256}.jpg"
    )

    try:
        client.storage.from_(IMAGE_BUCKET).upload(
            path=object_path,
            file=image_bytes,
            file_options={
                "content-type": "image/jpeg",
                "cache-control": "3600",
                "upsert": "true",
            },
        )
    except Exception:
        logger.exception("Storage upload failed for capture %s", capture_id)
        try:
            (
                client.table("captures")
                .update({"upload_status": "upload_failed"})
                .eq("id", str(capture_id))
                .eq("device_id", device.id)
                .neq("upload_status", "uploaded")
                .execute()
            )
        except Exception:
            logger.exception("Could not mark failed upload for capture %s", capture_id)
        raise HTTPException(
            status_code=503,
            detail="Image upload failed; retry with the same capture ID and identical JPEG",
        ) from None

    metadata = {
        "image_path": object_path,
        "image_mime_type": "image/jpeg",
        "image_size_bytes": len(image_bytes),
        "image_width": image_width,
        "image_height": image_height,
        "image_sha256": image_sha256,
        "upload_status": "uploaded",
    }

    try:
        updated = (
            client.table("captures")
            .update(metadata)
            .eq("id", str(capture_id))
            .eq("device_id", device.id)
            .neq("upload_status", "uploaded")
            .select("id")
            .execute()
        )
        if not updated.data:
            # A concurrent identical upload may have completed the row.
            latest = _find_capture(client, device.id, capture_id)
            if not latest or latest.get("image_sha256") != image_sha256:
                raise RuntimeError("Capture metadata update returned no matching row")
    except Exception:
        logger.exception("Storage succeeded but capture metadata update failed: %s", capture_id)
        raise HTTPException(
            status_code=503,
            detail="Image reached Storage but metadata was not committed; retry the same capture ID and JPEG",
        ) from None

    try:
        job_id, job_status = _enqueue_capture(client, capture_id)
    except Exception:
        logger.exception("Image stored but processing job enqueue failed for %s", capture_id)
        raise HTTPException(
            status_code=503,
            detail="Image is stored, but AI processing could not be queued; retry the same upload",
        ) from None

    return CaptureUploadResponse(
        capture_id=capture_id,
        status="uploaded",
        upload_status="uploaded",
        image_mime_type="image/jpeg",
        image_size_bytes=len(image_bytes),
        image_width=image_width,
        image_height=image_height,
        image_sha256=image_sha256,
        processing_job_id=job_id,
        processing_status=job_status,
    )


@router.put(
    "/{capture_id}/image",
    response_model=CaptureUploadResponse,
    summary="Upload the JPEG for a registered capture",
    description=(
        "Send the raw JPEG bytes as the request body with Content-Type: image/jpeg. "
        "Register the capture first. Retry using the same capture ID and identical bytes."
    ),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "image/jpeg": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
)
async def upload_capture_image(
    capture_id: UUID,
    request: Request,
    device: AuthenticatedDevice = Depends(require_device),
) -> CaptureUploadResponse:
    content_type = request.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type != "image/jpeg":
        raise HTTPException(
            status_code=415,
            detail="Content-Type must be image/jpeg",
        )

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared_length = int(content_length)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header") from None
        if declared_length < 1:
            raise HTTPException(status_code=400, detail="JPEG body is empty")
        if declared_length > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="JPEG exceeds the 10 MiB upload limit")

    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total_bytes += len(chunk)
        if total_bytes > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="JPEG exceeds the 10 MiB upload limit")
        chunks.append(chunk)

    image_bytes = b"".join(chunks)
    image_width, image_height = _inspect_jpeg(image_bytes)
    image_sha256 = hashlib.sha256(image_bytes).hexdigest()

    return await run_in_threadpool(
        _persist_capture_image,
        capture_id=capture_id,
        device=device,
        image_bytes=image_bytes,
        image_width=image_width,
        image_height=image_height,
        image_sha256=image_sha256,
    )
