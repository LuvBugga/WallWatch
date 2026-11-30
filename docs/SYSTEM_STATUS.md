# WallWatch system status

**Updated:** 2026-11-30. See [HANDOFF.md](HANDOFF.md) for full architecture, Git state, tests, constraints, and next steps; see [AI_MODEL_INTEGRATION.md](AI_MODEL_INTEGRATION.md) for the teammate model and capture experiments; see [HACKATHON_DEMO.md](HACKATHON_DEMO.md) for startup, hardware, Supabase, PWA, and demo procedures.

## Current verified state

- All three local migration IDs match production: `20261130110000`, `20261130115200`, `20261130115300`. No migration was deployed.
- Read-only Supabase checks found the ten expected tables readable, a private `wallwatch-images` bucket, and `WW-ESP32-001` active with a usable device credential.
- Read-only Supabase records for the device: two telemetry rows and one uploaded capture. Its approved job `18123ce6-d0be-492d-92a8-0306272c1f30` completed at attempt 1; inspection `502f1615-3ed9-48c6-8b06-4c9688d34505` is completed with zero detections and a verified private `overlay.jpg` object (1,459,858-byte JPEG). Latest telemetry firmware is `0.1.0`; DHT22=`read_error`, MPU6050=`unavailable`.
- The latest telemetry plus uploaded capture show that the firmware-tagged device path reached FastAPI/Supabase at least once. Current serial TLS output is unavailable, so the old EOF root cause has not been isolated.
- FastAPI exposes 20 OpenAPI paths / 21 HTTP operations. TestClient health and live readiness both returned HTTP 200; readiness reported Supabase connected. Uvicorn listener binding is not verified because sandbox socket permissions blocked the direct probe. `compileall` passes and all 26 offline `unittest` tests pass.
- Teammate's `ai_model/Wall-Crack-AI/models/best.pt` is integrated through `backend/app/model_adapter.py`. The model loaded on CPU and ran on `test_image/wall.jpg`: one class-0 `crack`, confidence 0.5067, segmentation polygon, 640 input, 1.4026 s inference; checkpoint SHA-256 is recorded in [AI_MODEL_INTEGRATION.md](AI_MODEL_INTEGRATION.md). CUDA is unavailable.
- All seven supplied crack-positive wall samples were evaluated offline at the unchanged production settings (CPU, confidence 0.25, `imgsz=640`). Each produced at least one class-0 mask detection; 10 detections total, valid overlays for all seven. Per-image dimensions, scores, boxes, polygon vertex counts, timings, and overlay links are in [AI_MODEL_INTEGRATION.md](AI_MODEL_INTEGRATION.md); complete polygon coordinates are in `backend/test_outputs/wall_samples/run_20261130T130331_825746Z/evaluation.json`. No negative samples were supplied, so false-positive performance is unknown.
- Read-only fetch of the WallWatch capture (3840×2160, 2,620,856 bytes) followed by inference returned zero detections/no mask in 0.884 s at the current settings. With explicit approval, guarded one-shot processing completed job `18123ce6-d0be-492d-92a8-0306272c1f30`, capture `207b9ac6-38be-4ad7-83fb-1c9060d855c3`, on attempt 1/3. The model sample-image prediction above is a separate image.
- Read-only post-run verification found completed inspection `502f1615-3ed9-48c6-8b06-4c9688d34505`, zero `crack_measurements` rows, capture linkage intact, and the expected 1,459,858-byte JPEG overlay present in private Storage. No errors remained on the completed queue row.
- Capture visual inspection shows a city panorama, not a close-up wall image. Controlled runs found 1 candidate at confidence 0.1105 with threshold 0.10 and a clear false positive over the tower spire at `imgsz=1280`, threshold 0.25 (confidence 0.4663). Keep production defaults at 640/0.25 and recapture a wall close-up.
- Worker now defaults to the built-in adapter, loads root `.env` without overriding shell values, and fetches `device_id` for private artifact paths. CORS is allowlisted through `CORS_ORIGINS`; an owner-checked signed overlay route is available. Mocked worker tests verify zero-result completion, overlay upload, duplicate poll and retry after artifact upload failure.
- Worker requires a valid `overlay.jpg`, validates the configured private `wallwatch-images` bucket before downloading, and only marks inspections completed after overlay upload, summary update, and detection replacement succeed. Zero detections still complete with an overlay. Persistence uses upsert-by-capture and replacement detection rows; failure tests verify retries and no completed job on database errors. `scripts/run_worker_once.py --capture-id <CAPTURE_UUID>` is a guarded one-shot helper; it refuses unless that capture is the sole eligible job. Stop all other workers during preflight/run because the existing claim RPC is oldest-job based and preflight is not an atomic lock. The panorama job is completed.
- Firmware code already uses DHT22 GPIO15 and MPU6050 SDA13/SCL14 with sensor status and unit conversions. MPU6050 startup discovery now retries every five seconds while unavailable, addressing a possible transient initialization miss without changing the camera or network path. This is a code change only: Arduino compilation and physical serial validation remain unavailable here.
- Root environment verification: Python 3.13.17; backend dependencies and AI runtime import successfully; model checkpoint exists at `ai_model/Wall-Crack-AI/models/best.pt`. Pydantic environment variables override root `.env`; worker dotenv loading preserves pre-existing shell values. No secret values were printed.
- Live read-only relationship check: Auth Admin confirms owner `a90cdc11-464b-4d96-8525-4762d84a0ce1`; asset `WallWatch Demo Building` = `7d4b39c0-e9f2-46e7-ae54-4e09c33ae77d`; wall `Main Inspection Wall` = `f7931fe2-12ad-4f6a-8eb0-3cfde68bf725`; active `WW-ESP32-001` = `c0b7cdf6-e2b8-40a2-8bf5-06fc57918228`, assigned to that wall. No writes were made.
- Current backend verification: `compileall` passes and 26 offline unit tests pass. Live Supabase worker persistence, authenticated browser session and CORS network preflight remain unverified.

## Implemented paths

- Firmware: `firmware/esp32cam/esp32cam.ino` and `firmware/esp32cam/README.md`.
- Isolated TLS sketch: `firmware/tls-diagnostic/tls-diagnostic.ino`.
- Device backend: `backend/app/api/routes/{devices,telemetry,captures,health}.py`.
- User/PWA backend: `backend/app/api/routes/user_data.py`; separate user/device auth in `backend/app/api/deps.py`; schemas in `backend/app/schemas/`.
- Worker: `backend/app/worker.py`; job queue RPCs are in the already-applied local migration `supabase/migrations/20261130115300_processing_queue_functions.sql`.
- Current PWA route contract: `docs/api-contracts/README.md`; device capture contract: `docs/api-contracts/captures.md`.
- Read-only Supabase check: `scripts/verify_supabase_readonly.py`.

## Blockers

1. The backend provides read access to devices assigned to an owned wall but has no PWA-facing assignment mutation endpoint. Confirm whether the PWA must change assignments; verify a new capture's inherited `wall_id` when one is uploaded.
2. One approved live worker run is now verified. Any new production processing still requires explicit approval; the guarded one-shot helper refuses unless the requested capture is the only eligible job.
3. Worker persistence is verified by both mocked tests and one live panorama run. A new close-up capture is needed for a meaningful positive crack demo.
4. The TLS sketch has not been run; the available COM3/COM4 ports are Bluetooth modems, not the ESP32. Arduino CLI is unavailable, so current firmware compilation/flashing is unverified. The user reports the ESP32-CAM, DHT22 and MPU6050 physically worked in a previous project; no hardware troubleshooting is indicated.
5. Latest cloud telemetry still reports `read_error`/`unavailable`; fresh readings from the current flashed WallWatch firmware have not been demonstrated.
6. The PWA is teammate-owned and absent from this repository; valid user-token end-to-end UI/API verification remains outstanding.
7. Analytics is not implemented; aggregation requirements are undefined. The PWA can use paginated sensor, capture and inspection history meanwhile.

## Configuration and safety

- Backend config reads root `.env`; use `.env.example` only as a placeholder. Never read, print, commit, or expose `.env`, `firmware/esp32cam/secrets.h`, or private credentials.
- Firmware cloud mode remains off in its example. Never use insecure TLS or transmit tokens over HTTP.
- Do not redeploy existing migrations. Any new production migration, production record change, device assignment, RLS/Auth/Storage change, or processing of the production queue job requires explicit user approval.
- Do not push to GitHub. Do not replace the teammate's PWA/model or make structural-safety claims from model predictions.

## Verification commands

From `backend`:

```powershell
..\.venv\Scripts\python.exe -m compileall -q app tests
..\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

From repository root, the cloud checker is read-only:

```powershell
.\.venv\Scripts\python.exe scripts\verify_supabase_readonly.py
```

Firmware compilation for the latest source is not evidenced here. Use Arduino IDE with AI Thinker ESP32-CAM and Core 4.0.0 to compile/flash the already-integrated firmware. Physical hardware is reported as previously working; this task did not repeat hardware troubleshooting.
