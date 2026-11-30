# AI model integration status

## Actual project location and contents

The path requested in the handover (`ai/teammate_model/`) does not exist. The actual project is `ai_model/Wall-Crack-AI/`.

Inspected source files:

- `ai_model/Wall-Crack-AI/main.py` — separate FastAPI app. Loads `YOLO("models/best.pt")` at module import, accepts JPEG/PNG/WebP up to 8 MiB at `/predict`, runs `model.predict(..., conf=0.25)`, saves an annotated JPEG under `results/`, and returns `crack_detected`, `crack_count`, detections containing `class`, `confidence`, and `box`, plus image filename/URL and inference duration. It does not expose a `predict_cracks(image_bytes)` callable for the WallWatch worker, does not persist WallWatch inspection rows, and does not return segmentation geometry in the required worker format.
- `ai_model/Wall-Crack-AI/predict.py` — standalone test script with a module-global `YOLO("models/best.pt")`, hardcoded source `test_image/wall.jpg`, `conf=0.25`, and saved predictions. It has no reusable function.
- `ai_model/Wall-Crack-AI/test_model.py` — loads the checkpoint and prints model classes; it is a smoke script, not an automated test suite.
- `ai_model/Wall-Crack-AI/requirements.txt` — fully pinned environment. Main packages include `ultralytics==8.4.220`, `torch==2.15.0`, `torchvision==0.29.2`, `numpy==2.5.5`, `pillow==13.0.0`, `fastapi==0.165.0`, `python-multipart==0.0.34`, and `uvicorn==0.54.0`; use the file as the complete declared dependency list.
- `ai_model/Wall-Crack-AI/app/` — directory exists but contains no source files.
- `ai_model/Wall-Crack-AI/models/best.pt` — checkpoint present, 6,038,628 bytes.
- `test_image/` contains `wall.jpg` and `wall.jpg.jpg`; `results/` contains three prediction JPEGs; `runs/segment/` contains two saved wall JPEGs. `notebooks/` is present but no files were found.

The model project has a nested `.git` repository on branch `building` with no commits; its project files and `models/` are untracked there. The nested `.git` must not be pushed or treated as a completed submodule without the user's decision.

## Checkpoint architecture inspection

Initial static inspection of the `.pt` file identified these metadata references:

- Ultralytics `SegmentationModel` and `Segment` head.
- `yolo11n-seg.yaml` / `yolo11n-seg.pt` architecture identifiers.
- `names` maps class `0` to `crack`.

Actual local inference subsequently confirmed segmentation masks are returned. No accuracy or validation metric was inspected or claimed.

## Integration and local inference evidence (2026-11-30)

`ai_model/Wall-Crack-AI/venv/pyvenv.cfg` points to a stale Python installation path and is not usable here. The repository `.venv` was used instead; the actual checkpoint has now been loaded and run as documented below.

WallWatch adapter: `backend/app/model_adapter.py`. Configure the worker with:

```powershell
$env:WALLWATCH_MODEL_ADAPTER = "app.model_adapter:build_adapter"
```

The adapter resolves `best.pt` relative to the repository by default, loads the model once, uses the teammate API's confidence threshold (0.25) and 640-pixel inference input, and selects CUDA when available (otherwise CPU). Override with `WALLWATCH_MODEL_CHECKPOINT`, `WALLWATCH_MODEL_CONFIDENCE`, and `WALLWATCH_MODEL_IMAGE_SIZE` if needed. It returns class IDs/names, confidence, image-pixel polygon geometry with a pixel XYXY bounding box when masks are available (box fallback otherwise), pixel bounding-box area, summary metadata, checkpoint SHA-256 version, inference device/time, and a JPEG overlay artifact. The original checkpoint is preserved.

The worker entry point remains `backend/app/worker.py`; it imports the configured adapter once and reuses it across jobs. It downloads and validates the JPEG, calls inference under its timeout, normalizes output, upserts the inspection by capture, replaces detection rows idempotently, uploads artifacts into the capture's private bucket, and completes/retries the queue job using existing lease RPCs. The capture query now includes `device_id`, which artifact storage paths require. Existing migration columns support all persisted fields; no migration was added.

### Verified local run

- Runtime installed in the repository `.venv`: Python 3.13.17, PyTorch 2.15.0, Ultralytics 8.4.220, torchvision 0.29.2.
- Checkpoint loaded on CPU; CUDA was unavailable.
- Sample `ai_model/Wall-Crack-AI/test_image/wall.jpg` (1200×1600, 51,737 bytes) produced one class-0 `crack` detection with confidence 0.5067059 and a segmentation polygon. The actual model call took 1.4026 seconds (1.429 seconds including adapter overhead).
- Read-only download of the existing WallWatch capture (3840×2160, 2,620,856 bytes) followed by local inference took 0.884 seconds (1.003 seconds including adapter overhead) on CPU. The actual model returned zero detections and no segmentation mask for this image; its annotated overlay encoded to 1,459,858 bytes. With explicit user approval, the corresponding production job was later processed once; see the verified inspection details in `SYSTEM_STATUS.md`.
- Inference input size: 640; threshold: 0.25. Checkpoint SHA-256: `0e24d636cad81298307d97ae2cfdc1d6f848c94e82c133614aeefdc94a82588c`.
- This is a smoke prediction on the teammate's sample, not an accuracy evaluation or a real WallWatch camera capture.

### Actual queued capture diagnosis

The queued capture was read from private Storage without claiming its job. Database SHA-256 matched the downloaded 2,620,856-byte JPEG. It decodes as RGB, 3840×2160, with no EXIF orientation. Visual inspection shows a distant city panorama dominated by rooftops and a church/tower spire, not a close-up wall surface. That scene is the likely explanation for the 640/0.25 zero-detection result; capture target/scale is wrong for this demo, not image decoding or a channel-order bug.

Controlled CPU inference on the same RGB PIL image:

| Confidence | `imgsz` | Result | Interpretation |
|---:|---:|---|---|
| 0.25 | 640 | 0 detections | Current adapter setting; valid empty result. |
| 0.10 | 640 | 1 mask detection, 0.1105 | Below teammate API's threshold; weak candidate. |
| 0.05 | 640 | 2 detections, maximum 0.1105 | More low-confidence candidates. |
| 0.05 | 960 | 0 detections | No consistent improvement. |
| 0.25 | 1280 | 1 mask detection, 0.4663 | Visibly false positive: the mask/box covers the tower spire. |

The false positive is evidence to retain 640/0.25 as the worker default rather than lower threshold or increase resolution to manufacture a positive result. A correct demo needs a new device capture aimed closely at a real wall, plus the supplied known-positive sample as a separately labelled model-only demonstration. The actual job `18123ce6-d0be-492d-92a8-0306272c1f30` for capture `207b9ac6-38be-4ad7-83fb-1c9060d855c3` was completed once with explicit approval; it produced inspection `502f1615-3ed9-48c6-8b06-4c9688d34505`, zero detections, and a verified private overlay. Do not rerun it.

### Seven supplied wall-sample evaluation

Ran `scripts/evaluate_wall_samples.py` with the same checkpoint, RGB/PIL preprocessing, confidence 0.25, `imgsz=640`, CPU and current adapter postprocessing. The seven source images are user-supplied, provisionally crack-positive; there are no crack-free samples or segmentation ground-truth annotations, so these results are inference outputs, not accuracy/recall validation. The production threshold/size were not changed.

| Image | Dimensions | Count | Confidence(s) and XYXY bbox in pixels | Polygon vertices | Inference (s) | Overlay |
|---|---:|---:|---|---:|---:|---|
| IMG_20261130_182029592.jpg | 3072×4080 | 1 | .8268: (323,34)–(1783,4080) | 604 | 1.2518 | [overlay](../backend/test_outputs/wall_samples/run_20261130T130331_825746Z/overlays/IMG_20261130_182029592_overlay.jpg) |
| IMG_20261130_182033379.jpg | 3072×4080 | 2 | .8044: (966,930)–(1755,4072); .4068: (1299,3)–(1565,1143) | 461; 159 | .2436 | [overlay](../backend/test_outputs/wall_samples/run_20261130T130331_825746Z/overlays/IMG_20261130_182033379_overlay.jpg) |
| IMG_20261130_182039602.jpg | 3072×4080 | 1 | .7578: (1035,299)–(1648,3754) | 443 | .2192 | [overlay](../backend/test_outputs/wall_samples/run_20261130T130331_825746Z/overlays/IMG_20261130_182039602_overlay.jpg) |
| IMG_20261130_182044639.jpg | 4080×3072 | 1 | .8484: (1524,5)–(2387,3063) | 444 | .2198 | [overlay](../backend/test_outputs/wall_samples/run_20261130T130331_825746Z/overlays/IMG_20261130_182044639_overlay.jpg) |
| IMG_20261130_182059662.jpg | 3072×4080 | 2 | .6832: (1315,73)–(2203,4075); .4005: (1345,2369)–(1538,4080) | 549; 145 | .1954 | [overlay](../backend/test_outputs/wall_samples/run_20261130T130331_825746Z/overlays/IMG_20261130_182059662_overlay.jpg) |
| IMG_20261130_182105751.jpg | 3072×4080 | 1 | .4938: (1255,360)–(1625,4077) | 555 | .2130 | [overlay](../backend/test_outputs/wall_samples/run_20261130T130331_825746Z/overlays/IMG_20261130_182105751_overlay.jpg) |
| IMG_20261130_182125260.jpg | 3072×4080 | 2 | .7278: (1290,0)–(1591,4080); .2631: (1337,3456)–(1595,4079) | 506; 102 | .2205 | [overlay](../backend/test_outputs/wall_samples/run_20261130T130331_825746Z/overlays/IMG_20261130_182125260_overlay.jpg) |

All predictions are class 0 `crack`; all 7 images produced at least one mask and a valid overlay JPEG (10 detections total). Full unrounded boxes and every segmentation polygon coordinate are preserved in [evaluation.json](../backend/test_outputs/wall_samples/run_20261130T130331_825746Z/evaluation.json); [overview.jpg](../backend/test_outputs/wall_samples/run_20261130T130331_825746Z/overview.jpg) is a visual contact sheet. Outputs are under a new timestamped folder and did not overwrite source images or model files. The first timing includes cold model inference/warm-up overhead; later calls were ~0.20–0.24 s on CPU.

### Worker configuration and local demonstration

Install the model project's pinned requirements into a Python environment compatible with the teammate's checkpoint, then install `backend/requirements.txt` into the same environment. From the repository root:

```powershell
$env:WALLWATCH_MODEL_ADAPTER = "app.model_adapter:build_adapter"
..\.venv\Scripts\python.exe -m app.worker # run from backend directory
```

The adapter itself can be smoke-run from repository root with:

```powershell
..\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'backend'); from app.model_adapter import build_adapter; from pathlib import Path; a=build_adapter(); print(a.predict_cracks(Path('ai_model/Wall-Crack-AI/test_image/wall.jpg').read_bytes())['inspection'])"
```

`process_one()` claims real queue work. It was used once on the explicitly approved panorama job listed above. Do not process other production jobs without explicit approval.

The original model project's separate API (`main.py`) can still be run independently. The worker adapter does not replace it or change the teammate's source/checkpoint.

The worker's expected payload remains:

```python
{
    "inspection": {
        "model_name": "...",
        "model_version": "...",
        "confidence_threshold": 0.25,
        "inference_device": "cpu|cuda|...",
        "summary": {},
    },
    "detections": [
        {
            "class_id": 0,
            "class_name": "crack",
            "confidence": 0.91,
            "geometry": {"type": "polygon|box", "...": "..."},
            "metrics": {},
        }
    ],
    # Optional JPEG artifacts:
    "artifacts": [{"name": "overlay.jpg", "image_bytes": b"..."}],
}
```

The worker persists this output to `inspections` and `crack_measurements` and optional JPEGs to private `wallwatch-images`; its API removes private Storage paths from user-visible summaries. Do not use the model API's current local filesystem result URL as a PWA image URL, and do not add a replacement AI service or train a new model.

## Next model-specific actions

1. Capture a new close-up and verify its uploaded record and assigned wall relationship.
2. Obtain explicit approval before processing that new **production** job, then verify inspection, detections, uploaded overlay, completed queue state, and FastAPI retrieval.
3. Preserve the no-fabricated-predictions rule; do not make accuracy or structural-safety claims without labelled evaluation.
