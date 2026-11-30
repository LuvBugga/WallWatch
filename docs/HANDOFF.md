# WallWatch handover

**Prepared:** 2026-11-30  
**Repository:** `D:\Projects\Group_Projects\WallWatch`  
**State:** Working device-to-cloud evidence exists; the complete AI/PWA/hardware demo is not yet verified.

## A. Architecture

```text
AI Thinker ESP32-CAM + OV2640 + DHT22 + MPU6050
  ├─ verified HTTPS + device bearer token → FastAPI `/api/v1`
  ├─ POST telemetry → Supabase `sensor_readings`
  └─ register capture → upload JPEG → private `wallwatch-images`
                                             ↓
                              `processing_jobs` queue/RPCs
                                             ↓
                         backend AI worker + teammate YOLO11n-seg
                                             ↓
                   `inspections` + `crack_measurements`
                                             ↓
                    user-authenticated FastAPI read APIs → PWA
```

FastAPI authenticates device tokens by SHA-256 hash and authenticates PWA users through Supabase Auth. Since FastAPI uses the service role, user routes enforce ownership through `assets.owner_id → walls → captures`. The PWA does not use the service-role key or access private Storage directly.

## B. Implemented components and status

| Component | Files | Current status |
|---|---|---|
| ESP32-CAM firmware | `firmware/esp32cam/esp32cam.ino` | OV2640 capture, DHT22 GPIO15 polling, MPU6050 I2C GPIO13/14, verified TLS, device auth, telemetry, JPEG upload. Sensor conversion/status logic was already present; MPU6050 now retries discovery every 5 s while unavailable. Not compiled or physically retested in this environment. |
| Isolated TLS diagnostic | `firmware/tls-diagnostic/tls-diagnostic.ino`, `firmware/tls-diagnostic/secrets.example.h` | Tests Wi-Fi, NTP, DNS, certificate-verified TLS, internal heap and PSRAM separately. Prepared for Arduino IDE; not run on hardware. |
| Device APIs | `backend/app/api/routes/devices.py`, `telemetry.py`, `captures.py` | Device identity, idempotent telemetry, capture registration, JPEG validation, private Storage upload, queue enqueue. |
| User/PWA APIs | `backend/app/api/routes/user_data.py`, `backend/app/api/deps.py` | Separate Supabase user auth; owner-checked asset, wall, device, sensor, capture, inspection, detection, original-image and signed-overlay read APIs. Configurable credentialed CORS allowlist. |
| Worker | `backend/app/worker.py`, `backend/app/model_adapter.py`, `scripts/run_worker_once.py` | Model loads once; queue claim/lease/retry, validation, bounded inference, segmentation/box output, required valid `overlay.jpg`, private-bucket upload, idempotent inspection/detection persistence. Guarded one-shot helper fails closed unless its requested capture is the only eligible job. One approved panorama job was completed and verified; further production processing was not authorized in this phase. |
| API schemas/config | `backend/app/schemas/`, `backend/app/core/config.py`, `backend/app/integrations/supabase.py` | Pydantic contracts, root-relative `.env` loading, Supabase client. |
| Database | `supabase/migrations/20261130110000_initial_schema.sql`, `20261130115200_private_image_storage.sql`, `20261130115300_processing_queue_functions.sql` | All three local migration IDs match remote history. No migration was redeployed. |
| Device provisioning | `scripts/provision_device.py` | Creates random device token and stores only its hash. Not run during the handover. |
| Read-only cloud check | `scripts/verify_supabase_readonly.py` | Checks schema availability, device/credential status, telemetry/capture/object/job status, bucket privacy, and invalid-token rejection. Performs no writes. |
| API docs | `docs/api-contracts/README.md`, `docs/api-contracts/captures.md` | Current route contract and capture/device examples. |

## C. Test and integration evidence

- **Backend tests:** latest suite: 26 `unittest` tests pass; `compileall` passes for backend, tests, and the one-shot helper. Mocked queue tests cover zero detections with required overlay, missing overlay rejection, upload and database persistence failures, idempotent inspection/detection replacement, and completion ordering. Tests also cover owner-checked overlay URL signing, foreign wall/capture 404s, and CORS allow/deny policy.
- **API route smoke:** OpenAPI contains 20 paths (including `/`) and 21 HTTP operations. TestClient health and configured Supabase readiness both returned HTTP 200. A direct Uvicorn listener probe was blocked by sandbox socket permissions, so binding the documented server command could not be confirmed here. Offline authentication checks reject missing/invalid tokens with HTTP 401. A full user-token browser session was not tested.
- **Supabase migration history:** read-only `supabase migration list --remote` showed local and remote IDs match: `20261130110000`, `20261130115200`, `20261130115300`.
- **Supabase schema/storage:** read-only checks found the ten expected tables queryable and `wallwatch-images` private. Deliberately invalid device and user tokens were rejected with HTTP 401.
- **Device record:** `WW-ESP32-001` is active with a non-revoked, unexpired credential. This does not disclose or recover the raw token.
- **Demo wall assignment:** live read-only Auth Admin lookup matched owner `a90cdc11-464b-4d96-8525-4762d84a0ce1`. Exactly one asset `WallWatch Demo Building` (`7d4b39c0-e9f2-46e7-ae54-4e09c33ae77d`) and one child wall `Main Inspection Wall` (`f7931fe2-12ad-4f6a-8eb0-3cfde68bf725`) were found; active device `WW-ESP32-001` (`c0b7cdf6-e2b8-40a2-8bf5-06fc57918228`) points to that wall. Queries were read-only. The prior panorama capture remains linked as originally stored; new capture registration reads the device's current assignment through backend device authentication.
- **Environment readiness:** `.venv` uses Python 3.13.17; backend dependencies FastAPI 0.163.1, Uvicorn 0.55.0, Supabase 2.34.1 and Pillow 13.0.0 import successfully. Model dependencies PyTorch 2.15.0 CPU and Ultralytics 8.4.220 import; `best.pt` exists at `ai_model/Wall-Crack-AI/models/best.pt`. Pydantic settings environment variables override root `.env`, and worker `load_dotenv(..., override=False)` preserves shell values. No credentials were displayed.
- **ESP32-associated cloud records:** two telemetry rows; latest firmware `0.1.0`, DHT22 `read_error`, MPU6050 `unavailable`. The uploaded capture's explicitly approved job completed on 2026-11-30 at attempt 1. Inspection `502f1615-3ed9-48c6-8b06-4c9688d34505` is linked to capture `207b9ac6-38be-4ad7-83fb-1c9060d855c3`, status completed, with zero detections and a private overlay object (1,459,858 bytes, JPEG) verified in `wallwatch-images`.
- **Interpretation:** the firmware-tagged telemetry and uploaded capture demonstrate that this device path reached FastAPI/Supabase at least once. The source uses verified TLS, so this is evidence of successful HTTPS traffic at that time, but no serial log or isolated TLS result establishes the previous EOF root cause.
- **Firmware compilation:** not performed. Arduino CLI/IDE commands are unavailable here; COM3/COM4 are the only visible serial ports and were previously identified as Bluetooth modems, not the ESP32.
- **Physical sensors:** not re-tested. Source inspection confirms DHT22 init/read, UTC timestamp gating, no-stale-value handling, MPU6050 WHO_AM_I, conversion to m/s² and rad/s, and separate sensor status in telemetry. MPU6050 discovery now retries after transient startup misses.
- **Seven supplied wall photos:** all 7 evaluated offline at checkpoint SHA-256 recorded in AI docs, CPU, threshold .25, `imgsz=640`; 10 class-0 detections total, 7 valid overlay JPEGs. Results and polygons are saved under `backend/test_outputs/wall_samples/run_20261130T130331_825746Z/`. No negative samples were supplied, so false-positive performance is unmeasured.
- **Not performed:** isolated TLS hardware test; authenticated request with raw device token; authenticated PWA-user/live browser route test; new production telemetry/capture writes; processing a new close-up capture; full hardware-to-inspection/PWA demonstration. One live worker job was processed with explicit approval as recorded above.

## D. AI model inventory

The requested path `ai/teammate_model/` does **not** exist. The actual teammate project is `ai_model/Wall-Crack-AI/`, with checkpoint `models/best.pt` (6,038,628 bytes), YOLO11n-seg and class 0 `crack`. The checkpoint is integrated and actual sample/capture inference plus false-positive diagnostics are recorded in [AI_MODEL_INTEGRATION.md](AI_MODEL_INTEGRATION.md).

## E. Current blockers

1. The processed capture is a distant city panorama, not a wall close-up. Production 640/0.25 inference returned zero; 1280/0.25 falsely labels a tower spire as a crack. Capture a close-up wall image; do not tune for a false positive.
2. Any additional production job claim writes inspection/detection records and uploads an overlay, so explicit user approval is required.
3. DHT22 and MPU6050 cloud statuses remain `read_error` and `unavailable`; physical readings are unverified.
4. Firmware compilation and TLS diagnostics require Arduino IDE/CLI and the physical ESP32; available serial ports were Bluetooth modems.
5. The backend has no PWA-facing device-assignment mutation route and no analytics route. Current read-only monitoring APIs expose devices assigned to an owned wall and support latest/historical readings, captures, inspections and images. Add assignment management or analytics only if the teammate confirms these are required in the demo flow; analytics requirements are not defined.
6. The PWA is teammate-owned and absent. Configurable CORS, owner-checked APIs and signed original/overlay URLs are implemented; browser integration and a real end-user token session remain unverified.

## F. Recent changes and Git state

The outer repository reports **no commits** on branch `master`. Most project paths are untracked, so Git cannot reliably distinguish pre-existing files from later additions/modifications. The outer status also has a pre-existing `AD WallWatch.txt`: an empty file is staged as added but absent from the working tree. It was left untouched.

The model folder is itself a nested Git repository on branch `building`, also with no commits and its source/model files untracked. Do not push either repository. Avoid `git add` or cleanup until the user decides how to handle these nested/untracked states.

Recent implementation files (all still uncommitted; because the outer repository has no commits, this is a contextual change list rather than a Git diff):

- Updated in the working tree: `.env.example`, backend config/API/worker/tests, `backend/app/model_adapter.py`, `firmware/esp32cam/esp32cam.ino`, firmware README, and the AI/status/handoff/API/demo docs.
- Added in the working tree: `scripts/evaluate_wall_samples.py`, `docs/HACKATHON_DEMO.md`, and timestamped model evaluation JSON/overlays. Existing project additions listed above remain untracked because neither outer repository has commits.
- Present/restored in the outer tree: `supabase/migrations/20261130110000_initial_schema.sql`; it matches remote migration history. No migration contents were changed or redeployed in the latest implementation round.
- Present as a user-restored nested project: `ai_model/Wall-Crack-AI/`, including `models/best.pt`; its own `.git` remains uncommitted/untracked.

The adapter is validated on the seven supplied wall samples: 7/7 yielded masks and valid overlays, 10 detections total at the unmodified threshold .25 and image size 640. Full boxes/polygons are in the saved evaluation JSON. False-positive performance remains unmeasured because no negative samples were supplied. The teammate's existing single positive sample still returns one crack at .5067. The device panorama produced zero detections at production settings; the approved worker run persisted a completed zero-detection inspection and private overlay. A controlled 1280 run falsely labeled the tower spire; do not change production settings based on it. Firmware sensor logic was already integrated; MPU6050 now retries boot-time discovery. The teammate reports prior physical validation of ESP32-CAM, DHT22 and MPU6050; the current firmware source still needs compilation/flashing. No Arduino CLI is available here. The 26 backend tests pass. The one explicitly approved job was claimed and completed; no other production jobs, records, assignments or migrations were changed.

The worker now refuses inference results without a decodable `overlay.jpg`, only uploads artifacts to the configured private `wallwatch-images` bucket, and does not mark the inspection complete until overlay upload, summary update, and detection replacement return successfully. Zero detections remain valid when the overlay is present. Queue completion is issued after inspection completion. These operations span Storage and database requests rather than a single transaction; retries are idempotent, but a failure between inspection completion and queue completion can leave a temporary state mismatch.

For a future single-job run, stop all other worker processes and use `scripts/run_worker_once.py --capture-id <CAPTURE_UUID>`. It checks that the requested capture is the only eligible job and refuses if any other eligible/exhausted job could be affected. The prior panorama job is completed. Do not claim or process any other job without explicit approval.

## G. Prioritized next actions

1. **Compile and flash** using the IDE steps in `firmware/esp32cam/README.md`; cold boot and verify live DHT22/MPU6050 values/timestamps plus camera output in Serial Monitor.
2. **Capture a new wall close-up** with ESP32-CAM; the completed panorama is unsuitable for a positive crack demonstration.
3. Use the guarded one-shot helper for the new capture after verifying it is the only eligible job; then verify persisted inspection, detections (possibly empty), overlay, completed job and owner-authenticated retrieval.
4. **Verify cloud telemetry and capture** after the device has a reachable verified HTTPS API, NTP, and valid device token; confirm fresh sensor statuses and the new capture ID.
5. **Process the new capture and verify PWA reads** only after explicit approval for production job processing. Configure exact PWA origin in `CORS_ORIGINS`.

## H. Safety constraints

- Never read or print `.env`, `firmware/esp32cam/secrets.h`, or other private credentials. Do not expose or transmit credentials in docs/logs.
- Do not push to GitHub or rewrite/reset repository history.
- Do not modify production records, assign a device, process any additional production job, redeploy migrations, or change RLS/Auth/Storage settings without explicit user approval.
- Do not use insecure TLS or fabricate model predictions. Predictions are not structural-safety certification.
