"""Processing worker entry point; model code is supplied by the AI teammate.

Set WALLWATCH_MODEL_ADAPTER to ``package.module:build_adapter``. The factory
must return an object exposing ``predict_cracks(image_bytes)`` and return a
JSON-compatible mapping. This module deliberately refuses to fabricate output.
"""
from __future__ import annotations

import importlib
import io
import logging
import os
import queue
import re
import signal
import socket
import time
import threading
from datetime import datetime, timezone
from typing import Any, Callable

from dotenv import load_dotenv
from PIL import Image, UnidentifiedImageError

from app.core.config import PROJECT_ROOT
from app.integrations.supabase import get_supabase_client

# Keep worker configuration consistent with FastAPI; only the process sees the
# root .env values, and existing shell-provided values take precedence.
load_dotenv(PROJECT_ROOT / ".env", override=False)

logger = logging.getLogger("wallwatch.worker")
LEASE_SECONDS = 300
PRIVATE_IMAGE_BUCKET = "wallwatch-images"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_DIMENSION = 25_000
_stop = False
_inference_stuck = False
INFERENCE_TIMEOUT_SECONDS = max(10, int(os.getenv("WALLWATCH_INFERENCE_TIMEOUT_SECONDS", "240")))


def _request_stop(_signum: int, _frame: Any) -> None:
    global _stop
    _stop = True


def load_model_adapter() -> Any:
    target = os.getenv("WALLWATCH_MODEL_ADAPTER", "").strip() or "app.model_adapter:build_adapter"
    if ":" not in target:
        raise RuntimeError("WALLWATCH_MODEL_ADAPTER must use module:build_adapter or module:predict_cracks")
    module_name, factory_name = target.split(":", 1)
    module = importlib.import_module(module_name)
    factory: Callable[..., Any] = getattr(module, factory_name)
    if factory_name == "predict_cracks":
        if not callable(factory):
            raise TypeError("Configured predict_cracks is not callable")

        class DirectPredictionAdapter:
            predict_cracks = staticmethod(factory)

        return DirectPredictionAdapter()
    adapter = factory()
    if not callable(getattr(adapter, "predict_cracks", None)):
        raise TypeError("Model adapter must expose predict_cracks(image_bytes)")
    return adapter


def _job_row(value: Any) -> dict[str, Any] | None:
    if isinstance(value, list):
        value = value[0] if value else None
    return value if isinstance(value, dict) else None


def _validate_image(data: bytes) -> None:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Capture image is empty or exceeds the 10 MiB limit")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != "JPEG":
                raise ValueError("Capture object is not a JPEG")
            width, height = image.size
            if width < 1 or height < 1 or width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION or width * height > MAX_IMAGE_PIXELS:
                raise ValueError("Capture image dimensions exceed the processing limit")
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Capture JPEG is malformed") from exc


def _validate_private_capture_location(capture: dict[str, Any]) -> tuple[str, str]:
    bucket, path = capture.get("storage_bucket"), capture.get("image_path")
    if bucket != PRIVATE_IMAGE_BUCKET:
        raise ValueError("Capture is not in the configured private image bucket")
    if not path:
        raise ValueError("Capture is missing its private Storage location")
    return bucket, path


class _LeaseHeartbeat:
    """Renew a claimed job while download or inference is still running."""

    def __init__(self, client: Any, job_id: str, worker_id: str) -> None:
        self.client, self.job_id, self.worker_id = client, job_id, worker_id
        self.stopped = threading.Event()
        self.lost = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self.stopped.wait(60):
            try:
                renewed = self.client.rpc(
                    "renew_processing_job_lease",
                    {"p_job_id": self.job_id, "p_worker_id": self.worker_id},
                ).execute()
                if renewed.data is False:
                    logger.error("Processing job lease was lost", extra={"job_id": self.job_id})
                    self.lost.set()
                    return
            except Exception:
                logger.exception("Processing job lease renewal failed", extra={"job_id": self.job_id})

    def __enter__(self) -> "_LeaseHeartbeat":
        self.thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.stopped.set()
        self.thread.join(timeout=2)

    def ensure_owned(self) -> None:
        if self.lost.is_set():
            raise RuntimeError("processing_lease_lost")


def _predict_with_timeout(adapter: Any, image_bytes: bytes) -> dict[str, Any]:
    """Bound model call duration; a timed-out worker exits after recording retry state."""
    result_queue: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def run() -> None:
        try:
            result_queue.put((True, adapter.predict_cracks(image_bytes)))
        except BaseException as exc:  # Transfer model exceptions to the worker thread.
            result_queue.put((False, exc))

    thread = threading.Thread(target=run, name="wallwatch-inference", daemon=True)
    thread.start()
    try:
        succeeded, value = result_queue.get(timeout=INFERENCE_TIMEOUT_SECONDS)
    except queue.Empty as exc:
        global _stop, _inference_stuck
        _stop = True  # Do not start another inference while this one may still be running.
        _inference_stuck = True
        raise TimeoutError("model_inference_timeout") from exc
    if not succeeded:
        if isinstance(value, Exception):
            raise value
        raise RuntimeError("Model inference terminated unexpectedly") from value
    if not isinstance(value, dict):
        raise TypeError("predict_cracks must return a mapping")
    return value


def _normalize_result(result: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    inspection = result.get("inspection")
    detections = result.get("detections")
    artifacts = result.get("artifacts", [])
    if not isinstance(inspection, dict) or not isinstance(detections, list) or not isinstance(artifacts, list):
        raise TypeError("Model result requires inspection, detections, and artifacts")

    model_name = inspection.get("model_name")
    model_version = inspection.get("model_version")
    summary = inspection.get("summary", {})
    if not isinstance(model_name, str) or not model_name.strip():
        raise ValueError("inspection.model_name is required")
    if not isinstance(model_version, str) or not model_version.strip():
        raise ValueError("inspection.model_version is required")
    if not isinstance(summary, dict):
        raise TypeError("inspection.summary must be an object")
    threshold = inspection.get("confidence_threshold")
    if threshold is not None and (not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1):
        raise ValueError("confidence_threshold must be between 0 and 1")

    normalized_detections = []
    for index, item in enumerate(detections):
        if not isinstance(item, dict):
            raise TypeError(f"detections[{index}] must be an object")
        class_id, class_name, confidence = item.get("class_id"), item.get("class_name"), item.get("confidence")
        if not isinstance(class_id, int) or class_id < 0:
            raise ValueError(f"detections[{index}].class_id must be a non-negative integer")
        if not isinstance(class_name, str) or not class_name.strip():
            raise ValueError(f"detections[{index}].class_name is required")
        if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
            raise ValueError(f"detections[{index}].confidence must be between 0 and 1")
        geometry = item.get("geometry", {})
        metrics = item.get("metrics", {})
        if not isinstance(geometry, dict) or not isinstance(metrics, dict):
            raise TypeError(f"detections[{index}].geometry and metrics must be objects")
        normalized_detections.append({
            "class_id": class_id,
            "class_name": class_name,
            "confidence": float(confidence),
            "geometry": geometry,
            "metrics": metrics,
        })

    normalized_artifacts = []
    for index, item in enumerate(artifacts):
        if not isinstance(item, dict):
            raise TypeError(f"artifacts[{index}] must be an object")
        name, data = item.get("name"), item.get("image_bytes")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.jpg", name):
            raise ValueError(f"artifacts[{index}].name must be a safe .jpg filename")
        if not isinstance(data, bytes):
            raise TypeError(f"artifacts[{index}].image_bytes must be bytes")
        _validate_image(data)
        normalized_artifacts.append({"name": name, "image_bytes": data})

    if not any(item["name"] == "overlay.jpg" for item in normalized_artifacts):
        raise ValueError("Model result must include a valid overlay.jpg artifact")

    fields = {
        "model_name": model_name.strip(),
        "model_version": model_version.strip(),
        "confidence_threshold": float(threshold) if threshold is not None else None,
        "inference_device": inspection.get("inference_device"),
        "summary": summary,
    }
    if fields["inference_device"] is not None and not isinstance(fields["inference_device"], str):
        raise TypeError("inspection.inference_device must be a string or null")
    return fields, normalized_detections, normalized_artifacts


def persist_results(
    client: Any,
    job: dict[str, Any],
    capture: dict[str, Any],
    inspection_fields: dict[str, Any],
    detections: list[dict[str, Any]],
    artifacts: list[dict[str, Any]],
) -> None:
    """Idempotently persist model output using the checked-in 001 schema."""
    capture_id = str(job["capture_id"])
    now = datetime.now(timezone.utc).isoformat()
    started = (
        client.table("inspections")
        .upsert(
            {
                "capture_id": capture_id,
                "status": "processing",
                "model_name": inspection_fields["model_name"],
                "model_version": inspection_fields["model_version"],
                "confidence_threshold": inspection_fields["confidence_threshold"],
                "inference_device": inspection_fields["inference_device"],
                "summary": inspection_fields["summary"],
                "error_code": None,
                "error_message": None,
                "started_at": now,
                "completed_at": None,
            },
            on_conflict="capture_id",
        )
        .select("id")
        .execute()
        .data
        or []
    )
    if not started:
        raise RuntimeError("Inspection upsert returned no row")
    inspection_id = str(started[0]["id"])

    bucket, _ = _validate_private_capture_location(capture)
    artifact_paths = []
    for artifact in artifacts:
        path = (
            f"devices/{capture['device_id']}/captures/{capture_id}/"
            f"inspections/{inspection_id}/{artifact['name']}"
        )
        client.storage.from_(bucket).upload(
            path=path,
            file=artifact["image_bytes"],
            file_options={"content-type": "image/jpeg", "cache-control": "3600", "upsert": "true"},
        )
        artifact_paths.append(path)

    if not any(path.endswith("/overlay.jpg") for path in artifact_paths):
        raise RuntimeError("Required inspection overlay was not uploaded")

    summary = dict(inspection_fields["summary"])
    if artifact_paths:
        summary["artifact_paths"] = artifact_paths
    client.table("inspections").update({"summary": summary}).eq("id", inspection_id).execute()

    client.table("crack_measurements").delete().eq("inspection_id", inspection_id).execute()
    if detections:
        client.table("crack_measurements").insert(
            [{"inspection_id": inspection_id, **row} for row in detections]
        ).execute()

    completed = (
        client.table("inspections")
        .update({"status": "completed", "completed_at": now, "summary": summary})
        .eq("id", inspection_id)
        .select("id")
        .execute()
        .data
        or []
    )
    if not completed:
        raise RuntimeError("Inspection completion update returned no row")


def _mark_inspection_attempt(
    client: Any, capture_id: str, exc: Exception, terminal: bool
) -> None:
    try:
        client.table("inspections").upsert(
            {
                "capture_id": capture_id,
                "status": "failed" if terminal else "pending",
                "error_code": type(exc).__name__[:100],
                "error_message": str(exc)[:2000],
                "completed_at": datetime.now(timezone.utc).isoformat() if terminal else None,
            },
            on_conflict="capture_id",
        ).execute()
    except Exception:
        logger.exception("Could not persist failed inspection", extra={"capture_id": capture_id})


def process_one(adapter: Any, worker_id: str | None = None) -> bool:
    """Claim and process one job; returns False when the queue is empty."""
    client = get_supabase_client()
    worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
    claimed = client.rpc(
        "claim_processing_job",
        {"p_worker_id": worker_id, "p_lease_seconds": LEASE_SECONDS},
    ).execute()
    job = _job_row(claimed.data)
    if not job:
        return False

    job_id = str(job["id"])
    capture_id = str(job["capture_id"])
    try:
        with _LeaseHeartbeat(client, job_id, worker_id) as lease:
            capture_result = (
                client.table("captures")
                .select("id,device_id,storage_bucket,image_path,upload_status")
                .eq("id", capture_id)
                .limit(1)
                .execute()
            )
            captures = capture_result.data or []
            if not captures or captures[0].get("upload_status") != "uploaded":
                raise ValueError("Capture is missing or its image is not uploaded")
            capture = captures[0]
            bucket, path = _validate_private_capture_location(capture)
            image_bytes = client.storage.from_(bucket).download(path)
            if not isinstance(image_bytes, bytes):
                image_bytes = bytes(image_bytes)
            _validate_image(image_bytes)

            # Adapter contract is intentionally explicit: the teammate owns model
            # semantics and supplies normalized persistence payloads.
            result = _predict_with_timeout(adapter, image_bytes)
            inspection_fields, detections, artifacts = _normalize_result(result)
            lease.ensure_owned()
            persist_results(client, job, capture, inspection_fields, detections, artifacts)
        client.rpc(
            "complete_processing_job",
            {"p_job_id": job_id, "p_worker_id": worker_id},
        ).execute()
        logger.info("Processing job completed", extra={"job_id": job_id, "capture_id": capture_id})
    except Exception as exc:
        logger.exception("Processing job failed", extra={"job_id": job_id, "capture_id": capture_id})
        try:
            failed_job = client.rpc(
                "fail_processing_job",
                {
                    "p_job_id": job_id,
                    "p_worker_id": worker_id,
                    "p_error_code": type(exc).__name__[:100],
                    "p_error_message": str(exc)[:2000],
                    "p_retry_delay_seconds": min(3600, 30 * (2 ** max(0, int(job.get("attempt_count", 1)) - 1))),
                },
            ).execute()
            failed_row = _job_row(failed_job.data)
            if failed_row and failed_row.get("status") in {"queued", "failed"}:
                _mark_inspection_attempt(
                    client,
                    capture_id,
                    exc,
                    terminal=failed_row.get("status") == "failed",
                )
        except Exception:
            logger.exception("Could not record processing failure", extra={"job_id": job_id})
    return True


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)
    adapter = load_model_adapter()  # Load once and reuse across jobs.
    idle_sleep = max(1, int(os.getenv("WORKER_IDLE_SECONDS", "5")))
    try:
        while not _stop:
            if not process_one(adapter):
                time.sleep(idle_sleep)
    finally:
        close = getattr(adapter, "close", None)
        if callable(close) and not _inference_stuck:
            close()


if __name__ == "__main__":
    main()
