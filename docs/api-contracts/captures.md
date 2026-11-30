# WallWatch capture and image-upload API

Base path: `/api/v1/captures`

All endpoints require the device bearer token:

```http
Authorization: Bearer <device-token>
```

## 1. Register a capture

`POST /api/v1/captures`

Request:

```json
{
  "device_capture_id": "8b4f3ca5-2ee3-4f38-ae1f-4fbba0c02b7a",
  "captured_at_device": "2026-11-30T07:25:00Z"
}
```

`captured_at_device` is optional; if supplied, it must include a timezone offset. Generate `device_capture_id` once for the physical capture and reuse it if registration is retried.

Created response (`201`):

```json
{
  "capture_id": "server-generated-uuid",
  "status": "created",
  "upload_status": "awaiting_upload",
  "received_at": "2026-11-30T07:25:01Z"
}
```

A retry with the same device and `device_capture_id` returns the same `capture_id` with status `existing` and HTTP `200`.

## 2. Upload the JPEG

`PUT /api/v1/captures/{capture_id}/image`

Send raw JPEG bytes, not multipart form data:

```http
Content-Type: image/jpeg
Authorization: Bearer <device-token>
```

Limits: 10 MiB maximum file size; 25 megapixels maximum; valid JPEG only. The backend independently inspects the actual image rather than trusting the file extension or client metadata.

Success response (`200`):

```json
{
  "capture_id": "server-generated-uuid",
  "status": "uploaded",
  "upload_status": "uploaded",
  "image_mime_type": "image/jpeg",
  "image_size_bytes": 245120,
  "image_width": 800,
  "image_height": 600,
  "image_sha256": "64-character-lowercase-sha256",
  "processing_job_id": "server-generated-job-uuid",
  "processing_status": "queued"
}
```

An identical retry after the upload is committed returns `status: duplicate` and reuses the existing processing job. Reusing the same capture ID with different bytes after upload returns `409 Conflict`.

If Storage succeeds but metadata or job enqueueing fails, the API returns `503`. Retry the same capture ID with the identical JPEG. Enqueueing uses the database's idempotent `enqueue_capture_processing` RPC.

## Device integration sequence

1. Generate a UUID `device_capture_id` once when taking a picture.
2. Register it with `POST /api/v1/captures`.
3. Retain the returned server `capture_id`.
4. Send the exact JPEG buffer to `PUT /api/v1/captures/{capture_id}/image` with `Content-Type: image/jpeg`.
5. If the HTTP result is uncertain, retry the same request with the same capture ID and same JPEG bytes.
6. Do not create another capture ID merely because a request timed out. If the JPEG buffer is no longer available after a device restart, take a new picture and use a new capture ID; do not pretend the prior JPEG was retained.

The backend stores the object in the private `wallwatch-images` bucket using a content-addressed path under the authenticated device ID, records image metadata in `public.captures`, then enqueues AI processing.
