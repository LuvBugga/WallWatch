from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator


class CaptureCreate(BaseModel):
    """Register one physical camera capture before uploading its JPEG."""

    model_config = ConfigDict(extra="forbid")

    # Generate once on the device and reuse for every registration retry.
    device_capture_id: UUID
    captured_at_device: datetime | None = None

    @field_validator("captured_at_device")
    @classmethod
    def timestamp_must_include_timezone(
        cls, value: datetime | None
    ) -> datetime | None:
        if value is not None and (
            value.tzinfo is None or value.utcoffset() is None
        ):
            raise ValueError("captured_at_device must include a timezone offset")
        return value


class CaptureRegistrationResponse(BaseModel):
    capture_id: UUID
    status: Literal["created", "existing"]
    upload_status: Literal["awaiting_upload", "uploaded", "upload_failed"]
    received_at: datetime


class CaptureUploadResponse(BaseModel):
    capture_id: UUID
    status: Literal["uploaded", "duplicate"]
    upload_status: Literal["uploaded"]
    image_mime_type: Literal["image/jpeg"]
    image_size_bytes: int
    image_width: int
    image_height: int
    image_sha256: str
    processing_job_id: UUID
    processing_status: Literal["queued", "processing", "completed", "failed"]
