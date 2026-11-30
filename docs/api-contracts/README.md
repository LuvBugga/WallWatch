# WallWatch API contract

Base URL: the deployed HTTPS origin plus `/api/v1`. The route matrix records all current FastAPI operations. Device assignment mutation and analytics are not implemented; assigned-device reads and the telemetry/capture/inspection history needed for the core dashboard are implemented. The PWA must never receive the Supabase server secret key.

## Authentication

- Device routes use `Authorization: Bearer <provisioned-device-token>`. Tokens are generated once by `scripts/provision_device.py`; only their SHA-256 hashes are stored in `device_credentials`.
- User routes use `Authorization: Bearer <Supabase Auth access_token>`. FastAPI validates the token with Supabase Auth and enforces asset ownership. User and device auth are separate.
- Missing/invalid authentication: `401`; a resource outside the user's ownership scope is returned as `404`.
- JSON validation errors follow FastAPI's `422` response. Domain errors use `{"detail":"<message>"}`. Image-signing and device-ingestion transient failures return `503`; unexpected database errors on user read routes may currently return `500`.

Live read-only verification on 2026-11-30 confirmed owner `a90cdc11-464b-4d96-8525-4762d84a0ce1` owns asset `WallWatch Demo Building` (`7d4b39c0-e9f2-46e7-ae54-4e09c33ae77d`), with child wall `Main Inspection Wall` (`f7931fe2-12ad-4f6a-8eb0-3cfde68bf725`). Active device `WW-ESP32-001` (`c0b7cdf6-e2b8-40a2-8bf5-06fc57918228`) points to that wall. No database writes were made. Confirm a new capture's `wall_id` after upload; the historical panorama's wall association remains unchanged.

## Browser CORS

FastAPI allows credentialed browser requests from the comma-separated `CORS_ORIGINS` environment setting. Local defaults are `http://localhost:5173,http://127.0.0.1:5173`. Set it to the PWA's exact deployed origin(s) before the demo (scheme and host, no path), then restart FastAPI. Allowed methods are GET, POST, PUT and OPTIONS; allowed request headers are Authorization and Content-Type. Do not use wildcard origins with user credentials.

## Implemented endpoint and acceptance matrix

Ownership: **owner-chain** means the user token is verified by Supabase Auth and the resource is reached through `assets.owner_id → walls → captures`; foreign or missing resources return 404. **device** means the endpoint is restricted to the active authenticated device, not a user. **none** means intentionally public health status. Tests listed are offline/mock coverage in `backend/tests/test_contracts.py` unless marked live smoke below.

| Endpoint | Method | Authentication | Ownership enforcement | Response schema | Test coverage | Status |
|---|---|---|---|---|---|---|
| `/` | GET | None | None | object `{message, docs}` | No automated route assertion | Implemented |
| `/api/v1/health` | GET | None | None | `HealthResponse` | Live TestClient smoke: 200 | Implemented |
| `/api/v1/health/ready` | GET | None | DB connectivity probe | `ReadinessResponse`; 503 on DB failure | Live TestClient + configured Supabase: 200 ready | Implemented |
| `/api/v1/devices/me` | GET | Device bearer | Credential maps to active device | `DeviceIdentityResponse {id, device_uid, wall_id}` | Separate user/device verifier mocks; missing/short credential tests | Implemented |
| `/api/v1/telemetry` | POST | Device bearer | Device ID and current wall ID come from authenticated device | Request `TelemetryCreate`; response `TelemetryResponse` | Sensor validation and missing-auth tests; no DB write test | Implemented |
| `/api/v1/captures` | POST | Device bearer | Capture is inserted/looked up under authenticated device; wall inherited from device | Request `CaptureCreate`; response `CaptureRegistrationResponse` | Timestamp schema test; no DB route test | Implemented |
| `/api/v1/captures/{capture_id}/image` | PUT | Device bearer | Capture must belong to authenticated device | Raw JPEG; response `CaptureUploadResponse` | JPEG validation tests; worker covers separate storage behavior | Implemented |
| `/api/v1/auth/me` | GET | Supabase user bearer | Returns verified JWT user ID | object `{user_id}` | Missing user auth test; live user-token flow not tested | Implemented |
| `/api/v1/assets` | GET | Supabase user bearer | Filtered by `owner_id` | `RecordsPage` of asset objects | No direct route ownership test | Implemented |
| `/api/v1/assets/{asset_id}` | GET | Supabase user bearer | Query includes `owner_id`; foreign asset is 404 | Asset object `{id,name,description,address,timezone,archived_at,created_at,updated_at}` | No direct route test | Implemented |
| `/api/v1/assets/{asset_id}/walls` | GET | Supabase user bearer | Parent asset is owner-checked before wall query | `RecordsPage` of wall objects | No direct route test | Implemented |
| `/api/v1/walls/{wall_id}` | GET | Supabase user bearer | Wall’s asset must have matching `owner_id` | Wall object `{id,asset_id,name}` | Foreign wall/capture helper test | Implemented |
| `/api/v1/walls/{wall_id}/devices` | GET | Supabase user bearer | Owned wall checked before query | `RecordsPage` of safe device fields; no credentials | Foreign wall helper test; no list route test | Implemented (assigned devices view) |
| `/api/v1/walls/{wall_id}/sensor-readings` | GET | Supabase user bearer | Owned wall checked; query constrained by wall ID | `RecordsPage` of sensor fields | Schema sensor status tests; no route query test | Implemented; `limit=1` gives latest |
| `/api/v1/walls/{wall_id}/captures` | GET | Supabase user bearer | Owned wall checked; query constrained by wall ID | `RecordsPage` of capture metadata plus `processing_status` | No direct route test | Implemented |
| `/api/v1/captures/{capture_id}` | GET | Supabase user bearer | Capture’s wall/asset chain checked | `CaptureUserDetail` with nullable inspection summary | Foreign-capture detail route test | Implemented |
| `/api/v1/captures/{capture_id}/image` | GET | Supabase user bearer | Owner check before signing private original path | `ImageAccessResponse {capture_id,image_url,expires_in_seconds}` | Overlay signing covered; original signing lacks direct test | Implemented |
| `/api/v1/inspections` | GET | Supabase user bearer | Capture IDs first derived from owned walls | `InspectionListResponse` | No direct route test | Implemented |
| `/api/v1/inspections/{inspection_id}` | GET | Supabase user bearer | Inspection capture’s wall/asset chain checked | `InspectionDetail` (summary, capture, up to 500 detections) | Private summary stripping tested; no full detail route test | Implemented |
| `/api/v1/inspections/{inspection_id}/detections` | GET | Supabase user bearer | Inspection capture’s wall/asset chain checked before measurement query | `RecordsPage` of `CrackMeasurement` including geometry/metrics | No direct route test | Implemented |
| `/api/v1/inspections/{inspection_id}/overlay` | GET | Supabase user bearer | Owner check and completed status before signed URL | `ArtifactAccessResponse`; URL expires after 60 s | Signed overlay success test; foreign wall/capture denial helper test | Implemented |
| `/api/v1/assets/{asset_id}/analytics` | GET | — | — | — | None | **Not implemented** |

There is no user-facing device-assignment mutation endpoint. The PWA can view devices currently assigned to an owned wall and read `wall_id` via the device identity or capture response; demo assignment was configured outside this API. If the PWA must manage assignment, that is a separate write-capability requirement and is not part of this read-only acceptance contract.

Telemetry IDs must be reused when retrying a reading; capture upload retry semantics and JSON examples are in [captures.md](captures.md). Disconnected sensors use `unavailable` or `read_error` and null values. `ok` requires its timestamp and every value for that sensor group.

User list responses use `{"items":[...],"limit":50,"offset":0,"next_offset":50}` (`next_offset` is `null` on the final page). Sensor/capture history accepts RFC 3339 `from` and `to` timestamps with offsets; `from` is inclusive and `to` exclusive. An inspection detail includes `capture` metadata and `detections`; detections contain `class_id`, `class_name`, `confidence`, `geometry`, and `metrics`. Private image paths are omitted from JSON; use `/captures/{capture_id}/image` for the original and `/inspections/{inspection_id}/overlay` for the annotated overlay. Both return a 60-second signed URL after ownership validation.

### Capture-to-inspection polling

After capture upload, poll `GET /captures/{capture_id}` with the user's access token. The response contains `processing_status` (`queued`, `processing`, `completed`, or `failed`) and a nullable `inspection`. While queued/processing, the inspection may be absent or pending/processing. When completed, an empty `detections` list and `summary.detection_count: 0` are a valid result. A failed job includes a stable `error_code`; internal exception text is masked by the API.

### Display images

```javascript
const original = await fetch(`${api}/captures/${captureId}/image`, { headers: { Authorization: `Bearer ${accessToken}` } }).then(r => r.json());
const overlay = await fetch(`${api}/inspections/${inspectionId}/overlay`, { headers: { Authorization: `Bearer ${accessToken}` } }).then(r => r.json());
originalImage.src = original.image_url;
annotatedImage.src = overlay.image_url;
```

The returned signed URLs can be loaded directly as image sources. Fetch new URLs after their 60-second expiry; never persist the signed URL.

## Planned route (not implemented)

These names form the next proposed integration contract; they remain unavailable in this checkout.

| Method and path | Auth | Query/body | Purpose |
|---|---|---|---|
| `GET /api/v1/assets/{asset_id}/analytics` | User | `from`, `to`, `bucket` | Aggregated trends, not a safety certification |

Implemented list routes use `limit`/`offset` and return `next_offset`. Default `limit=50`, maximum `100`. Time filters require timezone offsets and use inclusive `from` and exclusive `to` bounds. Never expose service credentials, private Storage paths, or another user's records.

## Lifecycle states

- Capture `upload_status`: `awaiting_upload`, `uploaded`, `upload_failed`.
- Queue `processing_status`: `queued`, `processing`, `completed`, `failed`.
- Inspection `status`: `pending`, `processing`, `completed`, `failed`.

A completed inspection reports model identifier/version, timestamps and normalized detections. Zero detections is a valid completed result. A failed result reports a stable public error code. A model prediction is an inspection aid and must never be represented as structural-safety certification.

## Example requests

```sh
curl -H "Authorization: Bearer $DEVICE_TOKEN" \
  https://api.example.com/api/v1/devices/me
```

```sh
curl -X POST https://api.example.com/api/v1/captures \
  -H "Authorization: Bearer $DEVICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"device_capture_id":"8b4f3ca5-2ee3-4f38-ae1f-4fbba0c02b7a","captured_at_device":"2026-11-30T07:25:00Z"}'
```

```sh
curl -H "Authorization: Bearer $SUPABASE_USER_ACCESS_TOKEN" \
  'https://api.example.com/api/v1/assets?limit=50&offset=0'
```

All examples use placeholder hostnames and credentials.

```sh
curl -H "Authorization: Bearer $SUPABASE_USER_ACCESS_TOKEN" \
  'https://api.example.com/api/v1/inspections?wall_id=<WALL_UUID>&limit=50&offset=0'
```

```sh
curl -H "Authorization: Bearer $SUPABASE_USER_ACCESS_TOKEN" \
  'https://api.example.com/api/v1/inspections/<INSPECTION_UUID>'
```

The image URL route returns a short-lived private Storage URL only after ownership validation. Do not persist or share it beyond its 60-second expiry.
