# WallWatch hackathon demo runbook

## What is ready

- FastAPI ingestion/read APIs, device authentication, private JPEG Storage, and the processing queue are implemented.
- The teammate YOLO11n-seg checkpoint is integrated. The positive sample at `ai_model/Wall-Crack-AI/test_image/wall.jpg` returns one crack polygon (confidence 0.5067) on CPU in about 1.4 seconds.
- A mocked worker pass verifies zero detections complete successfully, artifacts upload, duplicate polls do not reprocess, and artifact upload failures request a bounded retry.
- User-authenticated APIs return the original capture and signed overlay URLs. Browser CORS is configurable.

## Known blockers to an honest end-to-end demo

- The existing private device capture (`3840×2160`, 2.62 MB) is a city panorama, not a wall close-up. At `imgsz=640`, `conf=0.25`, the model returns zero detections. A controlled `imgsz=1280`, `conf=0.25` run labels the tower spire as a crack (0.4663), a visible false positive. Keep the 640/0.25 default and capture an actual close-up wall.
- The panorama job `18123ce6-d0be-492d-92a8-0306272c1f30` for capture `207b9ac6-38be-4ad7-83fb-1c9060d855c3` was processed once with explicit approval. Inspection `502f1615-3ed9-48c6-8b06-4c9688d34505` completed with zero detections and a verified private overlay. Do not reprocess it.
- Live read-only checks confirmed `WallWatch Demo Building` / `Main Inspection Wall` and active `WW-ESP32-001` assignment. Verify a newly uploaded capture inherits the expected wall ID; the historical panorama association is unchanged.
- Latest cloud telemetry statuses are DHT22 `read_error` and MPU6050 `unavailable`. Physical sensor operation is not validated.
- Firmware has not been compiled or tested on the connected ESP32 in this environment.

## Services and startup

Requirements: repository `.venv`, backend dependencies, and teammate model dependencies installed in the same Python environment; Supabase project configured in the repository root `.env`; a device-reachable verified HTTPS API origin; and a private `wallwatch-images` Storage bucket. Do not expose the Supabase secret key or device token to the PWA.

Configure the PWA origin in local `.env`:

```dotenv
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
WALLWATCH_MODEL_ADAPTER=app.model_adapter:build_adapter
WALLWATCH_MODEL_CONFIDENCE=0.25
WALLWATCH_MODEL_IMAGE_SIZE=640
WALLWATCH_INFERENCE_TIMEOUT_SECONDS=240
```

Set `CORS_ORIGINS` to the PWA's exact deployed origin when hosted, then restart the API. Keep all private settings only in local `.env`; never paste keys into screenshots or frontend configuration.

Start FastAPI from the repository root:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000
```

Check the public health route and database readiness:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health/ready
```

In a separate terminal, start the worker only after confirming the queue contents and obtaining explicit approval to process the production job:

```powershell
Push-Location backend
..\.venv\Scripts\python.exe -m app.worker
Pop-Location
```

For a single explicitly approved production capture, stop every continuous worker first, confirm the target is the only eligible job, then run from the repository root:

```powershell
.\.venv\Scripts\python.exe scripts\run_worker_once.py --capture-id <NEW_CAPTURE_UUID>
```

The helper fails closed if another eligible/exhausted job could be claimed. Its preflight is not an atomic lock; keep all other workers stopped through completion. Confirm the capture and job status through the owner-authenticated API after it exits.

Check API health at `GET https://<api-host>/api/v1/health` and readiness at `/api/v1/health/ready`. The ESP32 must use a publicly reachable verified HTTPS origin; `localhost` is not reachable from the board.

## Firmware and physical validation

1. In Arduino IDE open `firmware/esp32cam/esp32cam.ino`; select AI Thinker ESP32-CAM and ESP32 Arduino Core 4.0.0.
2. Install Adafruit DHT sensor library and ArduinoJson. Use the existing private `secrets.h`; do not put secrets in a screenshot or commit.
3. Wire DHT22 data to GPIO15 and MPU6050 SDA/SCL to GPIO13/GPIO14. Use common ground, 3.3 V sensor logic, a stable 5 V board supply, and a DHT pull-up if the breakout lacks one.
4. Cold boot with the DHT22 connected; confirm camera init, MPU6050 WHO_AM_I detection, fresh DHT22 readings, and MPU6050 readings in the expected units. If the board fails to boot, disconnect GPIO15 data and debug the strap/pull-up before the demo.
5. Capture and inspect a close-up wall JPEG. Check the serial output for valid dimensions and sensor statuses. Do not label unavailable/error states as real readings.
6. Enable cloud mode only with the verified HTTPS endpoint and provisioned device token already held in the local firmware secrets file. Confirm telemetry acceptance, capture upload, and queue creation.
7. If sensors fail, show their real error/unavailable status and describe the limitation. Use the teammate's known-positive sample only as a separate, clearly labelled model demonstration.

## PWA connection

Use the concise contract in [api-contracts/README.md](api-contracts/README.md). The user signs in through Supabase Auth and sends its access token as `Authorization: Bearer <access_token>` to FastAPI. Poll `GET /api/v1/captures/{capture_id}` for `processing_status`; when completed, fetch inspection details and detection geometry. Empty detections are valid. Retrieve the original JPEG through `/captures/{capture_id}/image` and the annotated overlay through `/inspections/{inspection_id}/overlay`; both return private signed URLs that expire in 60 seconds.

The registered device token is for firmware routes only. The PWA receives neither that token nor the Supabase server key. For device-originated results to appear in owner-scoped reads, an existing wall must be assigned to the device and owned through the asset relationship.

## Read-only Supabase verification

Run these selects in Supabase SQL Editor after processing is explicitly approved. Replace placeholders with IDs from the API/job output:

```sql
select id, capture_id, status, attempt_count, max_attempts, last_error_code
from public.processing_jobs
where id = '<JOB_UUID>';

select id, capture_id, status, model_name, model_version,
       confidence_threshold, inference_device, summary, started_at, completed_at
from public.inspections
where capture_id = '<CAPTURE_UUID>';

select id, class_id, class_name, confidence, geometry, metrics
from public.crack_measurements
where inspection_id = '<INSPECTION_UUID>'
order by id;

select bucket_id, name, metadata->>'mimetype' as mime_type
from storage.objects
where bucket_id = 'wallwatch-images'
  and name like '%/inspections/<INSPECTION_UUID>/overlay.jpg';
```

The inspection should be `completed` even with zero measurements. The processing job should be `completed`; the overlay object should exist in the private bucket. Retrieve the same inspection through FastAPI with an authorized user token to prove the PWA boundary.

## Repeatable demo order

1. Show the device boot, verified HTTPS configuration, camera capture, and sensor values from the live serial monitor.
2. Show a close-up wall JPEG and accepted telemetry/capture response.
3. Show the queued capture and let the approved worker process it.
4. Show the completed processing state, inspection summary, detection polygons (or an honest empty list), and signed overlay through FastAPI.
5. Connect the PWA teammate's client to those authenticated routes and render the original and overlay.
6. Separately show `wall.jpg` from the teammate's sample set to demonstrate the positive crack prediction. Label it as a supplied sample, never as a device capture.

## Troubleshooting and limitations

- `401`: check the correct token type. Device bearer token is only for device ingestion; the PWA requires a Supabase Auth access token.
- Browser CORS failure: set the exact PWA origin in `CORS_ORIGINS` and restart FastAPI. Do not use `*` with credentials.
- `queued` never changes: confirm the worker starts with the configured adapter, model dependencies, and valid private Supabase configuration. Never start it on production without approval.
- No crack: check that the photo is a close-up wall image. The known panorama is unsuitable; larger input produced a false positive.
- Original/overlay URL expires: fetch a fresh signed URL through FastAPI.
- No device on the wall: confirm the active device's `wall_id` with `GET /api/v1/devices/me` or `GET /api/v1/walls/{wall_id}/devices`, then verify the new capture inherits that wall. Assignment changes are not exposed through this API.
- DHT22/MPU6050 currently lack physical verification; no firmware compile, live TLS serial log, authenticated PWA session, or production worker persistence has been demonstrated.
- Model results are not structural-safety certification or physical crack-width measurement.
