"""Offline checks for request validation and JPEG boundary handling."""
from __future__ import annotations

import io
import hashlib
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4
from unittest.mock import patch

from PIL import Image
from pydantic import ValidationError
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from starlette.datastructures import Headers

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.api.routes.captures import _inspect_jpeg  # noqa: E402
from app.api.deps import AuthenticatedUser, require_device, require_user  # noqa: E402
from app.api.routes.user_data import (
    _owned_capture,
    _public_inspection,
    _require_owned_wall,
    get_asset,
    get_capture_image_url,
    get_inspection,
    get_inspection_overlay_url,
    list_wall_devices,
)  # noqa: E402
from app.schemas.captures import CaptureCreate  # noqa: E402
from app.schemas.telemetry import TelemetryCreate  # noqa: E402
from app.worker import _normalize_result, _validate_private_capture_location, persist_results, process_one  # noqa: E402
from app.main import app  # noqa: E402


def _test_jpeg() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (8, 8), color="white").save(output, format="JPEG")
    return output.getvalue()


def _overlay_artifact() -> dict[str, object]:
    return {"name": "overlay.jpg", "image_bytes": _test_jpeg()}


class TelemetryContractTests(unittest.TestCase):
    def test_sensor_groups_can_independently_be_unavailable(self) -> None:
        sample = TelemetryCreate(
            device_event_id=uuid4(),
            dht22_status="unavailable",
            mpu6050_status="read_error",
        )
        self.assertIsNone(sample.temperature_c)
        self.assertIsNone(sample.accel_x_mps2)

    def test_ok_dht_requires_timestamp_and_both_values(self) -> None:
        with self.assertRaises(ValidationError):
            TelemetryCreate(
                device_event_id=uuid4(),
                dht22_status="ok",
                mpu6050_status="unavailable",
            )

    def test_failed_sensor_cannot_send_stale_values(self) -> None:
        with self.assertRaises(ValidationError):
            TelemetryCreate(
                device_event_id=uuid4(),
                dht22_status="read_error",
                temperature_c=21,
                mpu6050_status="unavailable",
            )


class CaptureContractTests(unittest.TestCase):
    def test_capture_timestamp_must_be_timezone_aware(self) -> None:
        with self.assertRaises(ValidationError):
            CaptureCreate(
                device_capture_id=uuid4(),
                captured_at_device=datetime(2026, 11, 30, 12, 0),
            )

    def test_valid_jpeg_is_accepted(self) -> None:
        output = io.BytesIO()
        Image.new("RGB", (8, 6), color="white").save(output, format="JPEG")
        self.assertEqual(_inspect_jpeg(output.getvalue()), (8, 6))

    def test_non_jpeg_is_rejected(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            _inspect_jpeg(b"not an image")
        self.assertEqual(raised.exception.status_code, 422)

    def test_jpeg_size_limit_is_enforced(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            _inspect_jpeg(b"x" * (10 * 1024 * 1024 + 1))
        self.assertEqual(raised.exception.status_code, 413)


class DeviceAuthenticationTests(unittest.TestCase):
    def test_user_and_device_tokens_use_separate_verifiers(self) -> None:
        token = "user-test-token-" + "x" * 48
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

        class User:
            id = "user-id"
        class AuthResponse:
            user = User()
        class Auth:
            def __init__(self): self.seen = None
            def get_user(self, value): self.seen = value; return AuthResponse()
        class UserClient:
            def __init__(self): self.auth = Auth()

        user_client = UserClient()
        with patch("app.api.deps.get_supabase_client", return_value=user_client):
            self.assertEqual(require_user(credentials).id, "user-id")
        self.assertEqual(user_client.auth.seen, token)

        class Result:
            def __init__(self, data): self.data = data
        class Query:
            def __init__(self, rows): self.rows, self.filters = rows, []
            def select(self, *_args): return self
            def eq(self, key, value): self.filters.append((key, str(value))); return self
            def limit(self, *_args): return self
            def execute(self):
                rows = [row for row in self.rows if all(str(row.get(k)) == v for k, v in self.filters)]
                return Result(rows)
        device_token = "device-test-token-" + "y" * 48
        device_credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=device_token)
        class DeviceClient:
            def __init__(self):
                self.tables = []
                self.rows = {
                    "device_credentials": [{"device_id": "device-id", "token_hash": hashlib.sha256(device_token.encode()).hexdigest(), "expires_at": None, "revoked_at": None}],
                    "devices": [{"id": "device-id", "device_uid": "WW-TEST", "wall_id": "wall-id", "status": "active"}],
                }
            def table(self, name): self.tables.append(name); return Query(self.rows[name])

        device_client = DeviceClient()
        with patch("app.api.deps.get_supabase_client", return_value=device_client):
            authenticated = require_device(device_credentials)
        self.assertEqual(authenticated.device_uid, "WW-TEST")
        self.assertEqual(device_client.tables, ["device_credentials", "devices"])

    def test_missing_credentials_are_rejected_without_database_access(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            require_device(None)
        self.assertEqual(raised.exception.status_code, 401)

    def test_user_auth_is_separate_and_rejects_missing_token(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            require_user(None)
        self.assertEqual(raised.exception.status_code, 401)

    def test_short_bearer_token_is_rejected_without_database_access(self) -> None:
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="short")
        with self.assertRaises(HTTPException) as raised:
            require_device(credentials)
        self.assertEqual(raised.exception.status_code, 401)


class WorkerModelContractTests(unittest.TestCase):
    def test_worker_rejects_non_private_or_incomplete_capture_locations(self) -> None:
        with self.assertRaisesRegex(ValueError, "private image bucket"):
            _validate_private_capture_location({"storage_bucket": "public-bucket", "image_path": "image.jpg"})
        with self.assertRaisesRegex(ValueError, "Storage location"):
            _validate_private_capture_location({"storage_bucket": "wallwatch-images", "image_path": None})
        self.assertEqual(
            _validate_private_capture_location({"storage_bucket": "wallwatch-images", "image_path": "private/image.jpg"}),
            ("wallwatch-images", "private/image.jpg"),
        )

    def test_zero_detections_require_and_keep_a_valid_overlay(self) -> None:
        fields, detections, artifacts = _normalize_result(
            {
                "inspection": {
                    "model_name": "teammate-yolo",
                    "model_version": "provided-checkpoint-v1",
                    "confidence_threshold": 0.25,
                    "inference_device": "cpu",
                    "summary": {"crack_detected": False, "detection_count": 0},
                },
                "detections": [],
                "artifacts": [_overlay_artifact()],
            }
        )
        self.assertEqual(fields["model_name"], "teammate-yolo")
        self.assertEqual(detections, [])
        self.assertEqual([item["name"] for item in artifacts], ["overlay.jpg"])

    def test_model_output_is_normalized_without_inventing_results(self) -> None:
        fields, detections, artifacts = _normalize_result(
            {
                "inspection": {
                    "model_name": "teammate-yolo",
                    "model_version": "provided-checkpoint-v1",
                    "confidence_threshold": 0.4,
                    "summary": {"source": "model"},
                },
                "detections": [
                    {
                        "class_id": 0,
                        "class_name": "crack",
                        "confidence": 0.91,
                        "geometry": {"type": "polygon", "points": [[1, 2], [3, 4]]},
                    }
                ],
                "artifacts": [_overlay_artifact()],
            }
        )
        self.assertEqual(fields["model_name"], "teammate-yolo")
        self.assertEqual(detections[0]["confidence"], 0.91)
        self.assertEqual([item["name"] for item in artifacts], ["overlay.jpg"])

    def test_missing_overlay_is_rejected_before_persistence(self) -> None:
        with self.assertRaisesRegex(ValueError, "overlay.jpg"):
            _normalize_result({
                "inspection": {"model_name": "m", "model_version": "v", "summary": {}},
                "detections": [],
                "artifacts": [],
            })

    def test_worker_rejects_model_output_without_provenance(self) -> None:
        with self.assertRaises(ValueError):
            _normalize_result({"inspection": {"summary": {}}, "detections": []})

    def test_worker_persistence_is_upserted_and_detection_rows_are_replaceable(self) -> None:
        class Result:
            def __init__(self, data=None):
                self.data = data or []
            def execute(self): return self

        class Query:
            def __init__(self, client, table):
                self.client, self.table, self.operation, self.payload = client, table, None, None

            def upsert(self, payload, **kwargs):
                self.operation, self.payload = "upsert", payload
                self.client.calls.append((self.table, self.operation, payload, kwargs))
                return self

            def update(self, payload):
                self.operation, self.payload = "update", payload
                self.client.calls.append((self.table, self.operation, payload, {}))
                return self

            def delete(self):
                self.operation = "delete"
                self.client.calls.append((self.table, self.operation, None, {}))
                return self

            def insert(self, payload):
                self.operation, self.payload = "insert", payload
                self.client.calls.append((self.table, self.operation, payload, {}))
                return self

            def select(self, *_args):
                return self

            def eq(self, *_args):
                return self

            def execute(self):
                if self.table == "inspections" and self.operation in {"upsert", "update"}:
                    return Result([{"id": "inspection-1"}])
                return Result()

        class FakeClient:
            def __init__(self):
                self.calls = []
                self.uploads = []
                class Bucket:
                    def __init__(self, client): self.client = client
                    def upload(self, **payload): self.client.uploads.append(payload)
                class Storage:
                    def __init__(self, client): self.bucket = Bucket(client)
                    def from_(self, _name): return self.bucket
                self.storage = Storage(self)

            def table(self, name):
                return Query(self, name)

        client = FakeClient()
        job = {"capture_id": "capture-1"}
        capture = {"device_id": "device-1", "storage_bucket": "wallwatch-images", "image_path": "capture/original.jpg"}
        fields = {
            "model_name": "teammate-model",
            "model_version": "v1",
            "confidence_threshold": 0.4,
            "inference_device": "cpu",
            "summary": {},
        }
        detections = [{"class_id": 0, "class_name": "crack", "confidence": 0.9, "geometry": {}, "metrics": {}}]
        artifacts = [_overlay_artifact()]
        persist_results(client, job, capture, fields, detections, artifacts)
        persist_results(client, job, capture, fields, detections, artifacts)
        upserts = [call for call in client.calls if call[0] == "inspections" and call[1] == "upsert"]
        detection_inserts = [call for call in client.calls if call[0] == "crack_measurements" and call[1] == "insert"]
        detection_deletes = [call for call in client.calls if call[0] == "crack_measurements" and call[1] == "delete"]
        self.assertEqual(len(upserts), 2)
        self.assertEqual(upserts[0][3]["on_conflict"], "capture_id")
        self.assertEqual(len(detection_inserts), 2)
        self.assertEqual(len(detection_deletes), 2)
        self.assertEqual(len(client.uploads), 2)
        self.assertTrue(all(item["path"].endswith("/overlay.jpg") for item in client.uploads))

    def test_worker_completes_empty_result_and_duplicate_poll_is_idempotent(self) -> None:
        class Result:
            def __init__(self, data=None):
                self.data = data or []
            def execute(self): return self

        image = io.BytesIO()
        Image.new("RGB", (16, 12), color="white").save(image, format="JPEG")
        jpeg = image.getvalue()
        job = {"id": "job-1", "capture_id": "capture-1", "attempt_count": 1}
        inspection_id = "inspection-1"

        class Query:
            def __init__(self, client, table):
                self.client, self.table, self.operation = client, table, None
                self.payload, self.wants_id = None, False

            def select(self, *_args): self.wants_id = True; return self
            def eq(self, *_args): return self
            def limit(self, *_args): return self
            def upsert(self, payload, **_kwargs): self.operation, self.payload = "upsert", payload; return self
            def update(self, payload): self.operation, self.payload = "update", payload; return self
            def delete(self): self.operation = "delete"; return self
            def insert(self, payload): self.operation, self.payload = "insert", payload; return self

            def execute(self):
                self.client.db_calls.append((self.table, self.operation, self.payload))
                self.client.events.append(("db", self.table, self.operation, self.payload))
                if self.table == "captures":
                    return Result([{"id": "capture-1", "device_id": "device-1", "storage_bucket": "wallwatch-images", "image_path": "image.jpg", "upload_status": "uploaded"}])
                if self.table == "inspections" and self.operation == "upsert":
                    return Result([{"id": inspection_id}])
                if self.table == "inspections" and self.operation == "update" and self.wants_id:
                    return Result([{"id": inspection_id}])
                return Result()

        class StorageBucket:
            def __init__(self, client): self.client = client
            def download(self, _path): return jpeg
            def upload(self, **payload):
                if self.client.fail_upload: raise RuntimeError("storage_upload_failed")
                self.client.uploads.append(payload)
                self.client.events.append(("upload", payload["path"]))

        class Storage:
            def __init__(self, client): self.client = client
            def from_(self, _bucket): return StorageBucket(self.client)

        class Client:
            def __init__(self, fail_upload=False):
                self.fail_upload, self.claimed = fail_upload, False
                self.db_calls, self.uploads, self.rpc_calls, self.events = [], [], [], []
                self.storage = Storage(self)
            def table(self, name): return Query(self, name)
            def rpc(self, name, params):
                self.rpc_calls.append((name, params))
                self.events.append(("rpc", name))
                if name == "claim_processing_job":
                    if self.claimed: return Result()
                    self.claimed = True
                    return Result([job])
                if name == "fail_processing_job": return Result([{"status": "queued"}])
                return Result([{"status": "completed"}])

        class Adapter:
            def predict_cracks(self, _image_bytes):
                return {
                    "inspection": {
                        "model_name": "test-model", "model_version": "test-checkpoint",
                        "confidence_threshold": 0.25, "inference_device": "cpu",
                        "summary": {"detection_count": 0},
                    },
                    "detections": [],
                    "artifacts": [{"name": "overlay.jpg", "image_bytes": jpeg}],
                }

        client = Client()
        with patch("app.worker.get_supabase_client", return_value=client):
            self.assertTrue(process_one(Adapter(), "test-worker"))
            self.assertFalse(process_one(Adapter(), "test-worker"))
        self.assertEqual(len(client.uploads), 1)
        self.assertIn(("crack_measurements", "delete", None), client.db_calls)
        self.assertFalse(any(call[0] == "crack_measurements" and call[1] == "insert" for call in client.db_calls))
        self.assertIn("complete_processing_job", [call[0] for call in client.rpc_calls])
        completed_inspection = next(i for i, event in enumerate(client.events) if event[:3] == ("db", "inspections", "update") and event[3].get("status") == "completed")
        uploaded_overlay = next(i for i, event in enumerate(client.events) if event[0] == "upload" and event[1].endswith("/overlay.jpg"))
        deleted_detections = next(i for i, event in enumerate(client.events) if event[:3] == ("db", "crack_measurements", "delete"))
        completed_job = next(i for i, event in enumerate(client.events) if event == ("rpc", "complete_processing_job"))
        self.assertLess(uploaded_overlay, deleted_detections)
        self.assertLess(deleted_detections, completed_inspection)
        self.assertLess(completed_inspection, completed_job)

    def test_worker_requeues_after_overlay_upload_failure(self) -> None:
        class Result:
            def __init__(self, data=None): self.data = data or []
            def execute(self): return self

        image = io.BytesIO()
        Image.new("RGB", (8, 8), color="white").save(image, format="JPEG")
        jpeg = image.getvalue()

        class Query:
            def __init__(self, client, table): self.client, self.table, self.operation, self.wants_id = client, table, None, False
            def select(self, *_args): self.wants_id = True; return self
            def eq(self, *_args): return self
            def limit(self, *_args): return self
            def upsert(self, payload, **_kwargs): self.operation, self.payload = "upsert", payload; return self
            def update(self, payload): self.operation, self.payload = "update", payload; return self
            def delete(self): self.operation = "delete"; return self
            def execute(self):
                self.client.db_calls.append((self.table, self.operation, getattr(self, "payload", None)))
                if self.table == "captures": return Result([{"id": "capture-1", "device_id": "device-1", "storage_bucket": "wallwatch-images", "image_path": "image.jpg", "upload_status": "uploaded"}])
                if self.table == "inspections" and self.operation == "upsert": return Result([{"id": "inspection-1"}])
                return Result()

        class Bucket:
            def download(self, _path): return jpeg
            def upload(self, **_payload): raise RuntimeError("storage_upload_failed")

        class Storage:
            def from_(self, _bucket): return Bucket()

        class Client:
            def __init__(self): self.claimed = False; self.db_calls = []; self.rpc_calls = []; self.storage = Storage()
            def table(self, name): return Query(self, name)
            def rpc(self, name, params):
                self.rpc_calls.append((name, params))
                if name == "claim_processing_job":
                    if self.claimed: return Result()
                    self.claimed = True
                    return Result([{"id": "job-1", "capture_id": "capture-1", "attempt_count": 1}])
                if name == "fail_processing_job": return Result([{"status": "queued"}])
                return Result()

        class Adapter:
            def predict_cracks(self, _image_bytes):
                return {"inspection": {"model_name": "m", "model_version": "v", "summary": {}}, "detections": [], "artifacts": [{"name": "overlay.jpg", "image_bytes": jpeg}]}

        client = Client()
        with patch("app.worker.get_supabase_client", return_value=client):
            with self.assertLogs("wallwatch.worker", level="ERROR"):
                self.assertTrue(process_one(Adapter(), "test-worker"))
        self.assertIn("fail_processing_job", [call[0] for call in client.rpc_calls])
        self.assertTrue(any(call[0] == "inspections" and call[1] == "upsert" and call[2].get("status") == "pending" for call in client.db_calls))
        self.assertNotIn("complete_processing_job", [call[0] for call in client.rpc_calls])

    def test_worker_requeues_when_detection_persistence_fails(self) -> None:
        jpeg = _test_jpeg()
        job = {"id": "job-1", "capture_id": "capture-1", "attempt_count": 1}

        class Result:
            def __init__(self, data=None): self.data = data or []
            def execute(self): return self

        class Query:
            def __init__(self, client, table): self.client, self.table, self.operation, self.payload, self.wants_id = client, table, None, None, False
            def select(self, *_args): self.wants_id = True; return self
            def eq(self, *_args): return self
            def limit(self, *_args): return self
            def upsert(self, payload, **_kwargs): self.operation, self.payload = "upsert", payload; return self
            def update(self, payload): self.operation, self.payload = "update", payload; return self
            def delete(self): self.operation = "delete"; return self
            def insert(self, payload): self.operation, self.payload = "insert", payload; return self
            def execute(self):
                self.client.db_calls.append((self.table, self.operation, self.payload))
                if self.table == "crack_measurements" and self.operation == "insert":
                    raise RuntimeError("database_insert_failed")
                if self.table == "captures":
                    return Result([{"id": "capture-1", "device_id": "device-1", "storage_bucket": "wallwatch-images", "image_path": "image.jpg", "upload_status": "uploaded"}])
                if self.table == "inspections" and self.operation == "upsert": return Result([{"id": "inspection-1"}])
                if self.table == "inspections" and self.operation == "update" and self.wants_id: return Result([{"id": "inspection-1"}])
                return Result()

        class Bucket:
            def download(self, _path): return jpeg
            def upload(self, **_payload): return {"Key": "overlay.jpg"}

        class Storage:
            def from_(self, _bucket): return Bucket()

        class Client:
            def __init__(self): self.claimed = False; self.db_calls = []; self.rpc_calls = []; self.storage = Storage()
            def table(self, name): return Query(self, name)
            def rpc(self, name, _params):
                self.rpc_calls.append(name)
                if name == "claim_processing_job":
                    if self.claimed: return Result()
                    self.claimed = True
                    return Result([job])
                if name == "fail_processing_job": return Result([{"status": "queued"}])
                return Result([{"status": "completed"}])

        class Adapter:
            def predict_cracks(self, _image_bytes):
                return {
                    "inspection": {"model_name": "m", "model_version": "v", "summary": {}},
                    "detections": [{"class_id": 0, "class_name": "crack", "confidence": 0.8}],
                    "artifacts": [{"name": "overlay.jpg", "image_bytes": jpeg}],
                }

        client = Client()
        with patch("app.worker.get_supabase_client", return_value=client):
            with self.assertLogs("wallwatch.worker", level="ERROR"):
                self.assertTrue(process_one(Adapter(), "test-worker"))
        self.assertIn("fail_processing_job", client.rpc_calls)
        self.assertNotIn("complete_processing_job", client.rpc_calls)
        self.assertFalse(any(table == "inspections" and op == "update" and payload.get("status") == "completed" for table, op, payload in client.db_calls))


class UserDataSafetyTests(unittest.TestCase):
    def test_foreign_asset_wall_device_capture_and_inspection_routes_return_404(self) -> None:
        asset_id, wall_id, capture_id, inspection_id, user_id = [str(uuid4()) for _ in range(5)]

        class Result:
            def __init__(self, data): self.data = data

        class Query:
            def __init__(self, rows): self.rows, self.filters = rows, []
            def select(self, *_args): return self
            def eq(self, key, value): self.filters.append((key, str(value))); return self
            def limit(self, *_args): return self
            def execute(self):
                rows = [row for row in self.rows if all(str(row.get(k)) == v for k, v in self.filters)]
                return Result(rows)

        class Client:
            def __init__(self):
                self.queried = []
                self.rows = {
                    "assets": [{"id": asset_id, "owner_id": str(uuid4()), "name": "Foreign asset"}],
                    "walls": [{"id": wall_id, "asset_id": asset_id, "name": "Foreign wall"}],
                    "devices": [{"id": str(uuid4()), "wall_id": wall_id}],
                    "captures": [{"id": capture_id, "wall_id": wall_id, "device_id": str(uuid4()), "upload_status": "uploaded", "image_path": "private.jpg", "storage_bucket": "wallwatch-images"}],
                    "inspections": [{"id": inspection_id, "capture_id": capture_id}],
                }
            def table(self, name): self.queried.append(name); return Query(self.rows[name])

        client = Client()
        with patch("app.api.routes.user_data.get_supabase_client", return_value=client):
            for action in (
                lambda: get_asset(UUID(asset_id), AuthenticatedUser(user_id)),
                lambda: list_wall_devices(UUID(wall_id), user=AuthenticatedUser(user_id)),
                lambda: get_capture_image_url(UUID(capture_id), AuthenticatedUser(user_id)),
                lambda: get_inspection(UUID(inspection_id), AuthenticatedUser(user_id)),
            ):
                with self.assertRaises(HTTPException) as raised:
                    action()
                self.assertEqual(raised.exception.status_code, 404)
        self.assertNotIn("devices", client.queried)
        self.assertNotIn("crack_measurements", client.queried)

    def test_foreign_wall_and_capture_are_hidden_by_owner_scope(self) -> None:
        wall_id, asset_id, user_id, capture_id = [str(uuid4()) for _ in range(4)]

        class Result:
            def __init__(self, data): self.data = data

        class Query:
            def __init__(self, rows): self.rows, self.filters = rows, []
            def select(self, *_args): return self
            def eq(self, key, value): self.filters.append((key, str(value))); return self
            def limit(self, *_args): return self
            def execute(self):
                rows = [row for row in self.rows if all(str(row.get(k)) == v for k, v in self.filters)]
                return Result(rows)

        class Client:
            rows = {
                "walls": [{"id": wall_id, "asset_id": asset_id, "name": "Foreign wall"}],
                "assets": [{"id": asset_id, "owner_id": str(uuid4())}],
                "captures": [{"id": capture_id, "wall_id": wall_id}],
            }
            def table(self, name): return Query(self.rows[name])

        client = Client()
        with self.assertRaises(HTTPException) as wall_error:
            _require_owned_wall(client, wall_id, user_id)
        self.assertEqual(wall_error.exception.status_code, 404)
        with self.assertRaises(HTTPException) as capture_error:
            _owned_capture(client, capture_id, user_id)
        self.assertEqual(capture_error.exception.status_code, 404)

    def test_private_storage_paths_are_removed_from_public_inspection(self) -> None:
        now = datetime.now(timezone.utc)
        public = _public_inspection(
            {
                "id": uuid4(),
                "capture_id": uuid4(),
                "status": "completed",
                "model_name": "model",
                "model_version": "v1",
                "confidence_threshold": None,
                "inference_device": None,
                "summary": {"counts": {"crack": 1}, "artifact_paths": ["private/path.jpg"]},
                "error_code": None,
                "error_message": None,
                "started_at": now,
                "completed_at": now,
                "created_at": now,
                "updated_at": now,
            }
        )
        self.assertEqual(public.summary, {"counts": {"crack": 1}})

    def test_overlay_url_is_signed_only_after_owner_check(self) -> None:
        inspection_id, capture_id, device_id, wall_id, asset_id, user_id = [str(uuid4()) for _ in range(6)]
        expected_path = f"devices/{device_id}/captures/{capture_id}/inspections/{inspection_id}/overlay.jpg"

        class Result:
            def __init__(self, data): self.data = data

        class Query:
            def __init__(self, rows): self.rows, self.filters = rows, []
            def select(self, *_args): return self
            def eq(self, key, value): self.filters.append((key, str(value))); return self
            def limit(self, *_args): return self
            def execute(self):
                return Result([row for row in self.rows if all(str(row.get(key)) == value for key, value in self.filters)])

        class Bucket:
            def __init__(self): self.calls = 0
            def create_signed_url(self, path, ttl):
                self.calls += 1
                self.path, self.ttl = path, ttl
                return {"signedURL": "https://storage.example/signed-overlay"}

        class Storage:
            def __init__(self): self.bucket = Bucket()
            def from_(self, _name): return self.bucket

        class Client:
            def __init__(self):
                self.storage = Storage()
                self.rows = {
                    "inspections": [{"id": inspection_id, "capture_id": capture_id, "status": "completed", "summary": {"artifact_paths": [expected_path]}}],
                    "captures": [{"id": capture_id, "device_id": device_id, "wall_id": wall_id, "storage_bucket": "wallwatch-images", "image_path": "private/original.jpg", "upload_status": "uploaded"}],
                    "walls": [{"id": wall_id, "asset_id": asset_id, "name": "Demo wall"}],
                    "assets": [{"id": asset_id, "owner_id": user_id}],
                }
            def table(self, name): return Query(self.rows[name])

        client = Client()
        with patch("app.api.routes.user_data.get_supabase_client", return_value=client):
            response = get_inspection_overlay_url(UUID(inspection_id), AuthenticatedUser(user_id))
        self.assertEqual(response.artifact_name, "overlay.jpg")
        self.assertEqual(response.image_url, "https://storage.example/signed-overlay")
        self.assertEqual(response.expires_in_seconds, 60)
        self.assertEqual(client.storage.bucket.path, expected_path)
        client.rows["assets"][0]["owner_id"] = str(uuid4())
        with patch("app.api.routes.user_data.get_supabase_client", return_value=client):
            with self.assertRaises(HTTPException) as denied:
                get_inspection_overlay_url(UUID(inspection_id), AuthenticatedUser(user_id))
        self.assertEqual(denied.exception.status_code, 404)
        self.assertEqual(client.storage.bucket.calls, 1)


class ApiSmokeTests(unittest.TestCase):
    def test_openapi_exposes_pwa_inspection_and_image_routes(self) -> None:
        paths = app.openapi()["paths"]
        self.assertIn("/api/v1/inspections", paths)
        self.assertIn("/api/v1/inspections/{inspection_id}", paths)
        self.assertIn("/api/v1/inspections/{inspection_id}/overlay", paths)
        self.assertIn("/api/v1/captures/{capture_id}/image", paths)

    def test_local_pwa_origin_is_allowed_for_authorization_preflight(self) -> None:
        cors_config = next(middleware for middleware in app.user_middleware if middleware.cls.__name__ == "CORSMiddleware")
        cors = cors_config.cls(app, **cors_config.kwargs)
        response = cors.preflight_response(
            Headers({
                "origin": "http://localhost:5173",
                "access-control-request-method": "GET",
                "access-control-request-headers": "authorization",
            })
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("access-control-allow-origin"), "http://localhost:5173")
        self.assertEqual(response.headers.get("access-control-allow-credentials"), "true")
        blocked = cors.preflight_response(
            Headers({
                "origin": "https://unlisted.example",
                "access-control-request-method": "GET",
                "access-control-request-headers": "authorization",
            })
        )
        self.assertEqual(blocked.status_code, 400)


if __name__ == "__main__":
    unittest.main()
