"""Run the configured WallWatch crack model on the supplied wall sample set.

Each run writes a new timestamped folder. Source images and the checkpoint are
only read; JSON prediction records and annotated JPEG overlays are separate.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
SAMPLES = BACKEND / "test_inputs" / "wall_samples"
OUTPUTS = BACKEND / "test_outputs" / "wall_samples"
sys.path.insert(0, str(BACKEND))

from app.model_adapter import CONFIDENCE_THRESHOLD, DEFAULT_CHECKPOINT, IMAGE_SIZE, build_adapter  # noqa: E402


def evaluate() -> Path:
    images = sorted(
        path for path in SAMPLES.iterdir()
        if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
    ) if SAMPLES.is_dir() else []
    if not images:
        raise FileNotFoundError(f"No supported images found in {SAMPLES}")

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    output_dir = OUTPUTS / f"run_{run_id}"
    overlay_dir = output_dir / "overlays"
    overlay_dir.mkdir(parents=True, exist_ok=False)

    adapter = build_adapter()
    records: list[dict[str, Any]] = []
    try:
        for source_path in images:
            image_bytes = source_path.read_bytes()
            with Image.open(source_path) as image:
                width, height = image.size
                image_format = image.format

            prediction = adapter.predict_cracks(image_bytes)
            overlay = prediction.get("artifacts", [])
            overlay_name = f"{source_path.stem}_overlay.jpg"
            if overlay:
                overlay_path = overlay_dir / overlay_name
                overlay_path.write_bytes(overlay[0]["image_bytes"])
                overlay_info: dict[str, Any] = {
                    "file": f"overlays/{overlay_name}",
                    "bytes": overlay_path.stat().st_size,
                }
            else:
                overlay_info = {"file": None, "bytes": 0}

            detections = []
            for item in prediction["detections"]:
                geometry = item["geometry"]
                bbox = geometry.get("bbox")
                if bbox is None and geometry.get("type") == "box":
                    bbox = {key: geometry[key] for key in ("x1", "y1", "x2", "y2")}
                detections.append({
                    "class_id": item["class_id"],
                    "class_name": item["class_name"],
                    "confidence": item["confidence"],
                    "bounding_box_xyxy_pixels": bbox,
                    "segmentation_polygon_pixels": geometry.get("points"),
                    "geometry": geometry,
                    "metrics": item["metrics"],
                })

            summary = prediction["inspection"]["summary"]
            records.append({
                "image_name": source_path.name,
                "image_format": image_format,
                "image_width": width,
                "image_height": height,
                "image_bytes": len(image_bytes),
                "provisional_label": "crack-positive (user supplied)",
                "detection_count": len(detections),
                "detections": detections,
                "inference_time_seconds": summary["inference_time_seconds"],
                "overlay": overlay_info,
            })

        report = {
            "run_id": run_id,
            "source_directory": str(SAMPLES.relative_to(ROOT)),
            "checkpoint": str(DEFAULT_CHECKPOINT.relative_to(ROOT)),
            "checkpoint_sha256": adapter.model_hash,
            "model_name": "Wall-Crack-AI YOLO11n-seg",
            "device": adapter.device,
            "confidence_threshold": CONFIDENCE_THRESHOLD,
            "image_size": IMAGE_SIZE,
            "negative_samples_available": 0,
            "false_positive_evaluation": "incomplete; no crack-free wall images supplied",
            "images_evaluated": len(records),
            "results": records,
        }
        report_path = output_dir / "evaluation.json"
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    finally:
        adapter.model = None

    print(json.dumps({
        "output_dir": str(output_dir),
        "report": str(report_path),
        "images_evaluated": len(records),
        "device": report["device"],
        "checkpoint_sha256": report["checkpoint_sha256"],
        "results": [
            {
                "image_name": row["image_name"],
                "dimensions": [row["image_width"], row["image_height"]],
                "detection_count": row["detection_count"],
                "inference_time_seconds": row["inference_time_seconds"],
                "overlay": row["overlay"]["file"],
            }
            for row in records
        ],
    }, indent=2))
    return output_dir


if __name__ == "__main__":
    evaluate()
