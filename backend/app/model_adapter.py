"""Adapter for the teammate-provided Ultralytics YOLO segmentation checkpoint.

The checkpoint is never modified. The model is loaded once by ``build_adapter``
and reused by the processing worker for every job handled by that process.
"""
from __future__ import annotations

import hashlib
import io
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from PIL import Image

from app.core.config import PROJECT_ROOT

load_dotenv(PROJECT_ROOT / ".env", override=False)

DEFAULT_CHECKPOINT = (
    Path(__file__).resolve().parents[2]
    / "ai_model"
    / "Wall-Crack-AI"
    / "models"
    / "best.pt"
)
CONFIDENCE_THRESHOLD = float(os.getenv("WALLWATCH_MODEL_CONFIDENCE", "0.25"))
IMAGE_SIZE = int(os.getenv("WALLWATCH_MODEL_IMAGE_SIZE", "640"))


class TeammateYoloAdapter:
    def __init__(self, checkpoint: Path | None = None) -> None:
        from ultralytics import YOLO
        import torch

        self.checkpoint = (checkpoint or Path(os.getenv("WALLWATCH_MODEL_CHECKPOINT", DEFAULT_CHECKPOINT))).resolve()
        if not self.checkpoint.is_file():
            raise FileNotFoundError(f"Model checkpoint does not exist: {self.checkpoint}")
        self.model = YOLO(str(self.checkpoint), task="segment")
        self.device = "cuda:0" if torch.cuda.is_available() else "cpu"
        self.model_hash = hashlib.sha256(self.checkpoint.read_bytes()).hexdigest()
        self.names = self.model.names

    def predict_cracks(self, image_bytes: bytes) -> dict[str, Any]:
        with Image.open(io.BytesIO(image_bytes)) as source:
            image = source.convert("RGB")
        width, height = image.size
        started = time.perf_counter()
        results = self.model.predict(
            source=image,
            conf=CONFIDENCE_THRESHOLD,
            imgsz=IMAGE_SIZE,
            device=self.device,
            verbose=False,
        )
        elapsed = time.perf_counter() - started
        result = results[0]
        import cv2
        import numpy as np

        plotted_bgr = result.plot()
        overlay = io.BytesIO()
        Image.fromarray(cv2.cvtColor(np.asarray(plotted_bgr), cv2.COLOR_BGR2RGB)).save(
            overlay, format="JPEG", quality=88, optimize=True
        )
        detections: list[dict[str, Any]] = []
        boxes = result.boxes
        masks = result.masks
        if boxes is not None:
            for index, box in enumerate(boxes):
                class_id = int(box.cls[0].item())
                confidence = float(box.conf[0].item())
                x1, y1, x2, y2 = (float(v) for v in box.xyxy[0].tolist())
                geometry: dict[str, Any]
                polygon: list[list[float]] = []
                if masks is not None and index < len(masks.xy):
                    polygon = [[float(x), float(y)] for x, y in masks.xy[index].tolist()]
                if len(polygon) >= 3:
                    geometry = {
                        "type": "polygon",
                        "points": polygon,
                        "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
                        "coordinate_space": "image_pixels",
                    }
                else:
                    geometry = {
                        "type": "box",
                        "x1": x1,
                        "y1": y1,
                        "x2": x2,
                        "y2": y2,
                        "coordinate_space": "image_pixels",
                    }
                class_name = str(self.names[class_id])
                detections.append({
                    "class_id": class_id,
                    "class_name": class_name,
                    "confidence": confidence,
                    "geometry": geometry,
                    "metrics": {"bbox_area_px2": max(0.0, x2 - x1) * max(0.0, y2 - y1)},
                })

        counts = dict(Counter(d["class_name"] for d in detections))
        return {
            "inspection": {
                "model_name": "Wall-Crack-AI YOLO11n-seg",
                "model_version": f"best.pt:sha256:{self.model_hash}",
                "confidence_threshold": CONFIDENCE_THRESHOLD,
                "inference_device": self.device,
                "summary": {
                    "crack_detected": any(d["class_name"] == "crack" for d in detections),
                    "detection_count": len(detections),
                    "counts": counts,
                    "image_width": width,
                    "image_height": height,
                    "image_size": IMAGE_SIZE,
                    "inference_time_seconds": round(elapsed, 4),
                    "segmentation_available": masks is not None,
                },
            },
            "detections": detections,
            "artifacts": [{"name": "overlay.jpg", "image_bytes": overlay.getvalue()}],
        }


def build_adapter() -> TeammateYoloAdapter:
    return TeammateYoloAdapter()
