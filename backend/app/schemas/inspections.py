from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


InspectionStatus = Literal["pending", "processing", "completed", "failed"]
JobStatus = Literal["queued", "processing", "completed", "failed"]


class CrackMeasurement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    class_id: int
    class_name: str
    confidence: float
    geometry: dict[str, Any]
    metrics: dict[str, Any]


class InspectionSummary(BaseModel):
    id: UUID
    capture_id: UUID
    status: InspectionStatus
    model_name: str | None
    model_version: str | None
    confidence_threshold: float | None
    inference_device: str | None
    summary: dict[str, Any]
    error_code: str | None
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class InspectionDetail(InspectionSummary):
    capture: dict[str, Any]
    detections: list[CrackMeasurement]


class InspectionListResponse(BaseModel):
    items: list[InspectionSummary]
    limit: int
    offset: int
    next_offset: int | None


class RecordsPage(BaseModel):
    items: list[dict[str, Any]]
    limit: int
    offset: int
    next_offset: int | None


class CaptureUserDetail(BaseModel):
    id: UUID
    device_id: UUID
    wall_id: UUID | None
    captured_at_device: datetime | None
    received_at: datetime
    storage_bucket: str
    upload_status: Literal["awaiting_upload", "uploaded", "upload_failed"]
    image_mime_type: str | None
    image_size_bytes: int | None
    image_width: int | None
    image_height: int | None
    processing_status: JobStatus | None
    inspection: InspectionSummary | None


class ImageAccessResponse(BaseModel):
    capture_id: UUID
    image_url: str
    expires_in_seconds: int


class ArtifactAccessResponse(BaseModel):
    inspection_id: UUID
    artifact_name: str
    image_url: str
    expires_in_seconds: int
