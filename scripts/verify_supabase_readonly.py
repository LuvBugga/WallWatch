"""Read-only connectivity/schema smoke check; never inserts, updates or deletes."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.integrations.supabase import get_supabase_client  # noqa: E402
from app.api.deps import require_device, require_user  # noqa: E402


TABLES = (
    "profiles",
    "assets",
    "walls",
    "devices",
    "device_credentials",
    "sensor_readings",
    "captures",
    "processing_jobs",
    "inspections",
    "crack_measurements",
)


def main() -> int:
    client = get_supabase_client()
    failed = False
    for table in TABLES:
        try:
            client.table(table).select("id").limit(0).execute()
            print(f"{table}: readable")
        except Exception as exc:
            failed = True
            print(f"{table}: unavailable ({type(exc).__name__})")

    try:
        rows = (
            client.table("devices")
            .select("id,status,wall_id")
            .eq("device_uid", "WW-ESP32-001")
            .limit(2)
            .execute()
            .data
            or []
        )
        statuses = ",".join(str(row.get("status")) for row in rows) or "none"
        print(f"WW-ESP32-001: {'registered' if rows else 'not registered'}; status={statuses}")
        failed = failed or not rows or any(row.get("status") != "active" for row in rows)
        if rows:
            print(f"WW-ESP32-001 wall assignment: {'assigned' if rows[0].get('wall_id') else 'unassigned'}")
            device_id = rows[0]["id"]
            readings = (
                client.table("sensor_readings")
                .select("received_at,firmware_version,dht22_status,mpu6050_status", count="exact")
                .eq("device_id", device_id)
                .order("received_at", desc=True)
                .limit(1)
                .execute()
            )
            print(f"WW-ESP32-001 telemetry rows: {readings.count or 0}")
            if readings.data:
                latest = readings.data[0]
                print(
                    "WW-ESP32-001 latest sample: "
                    f"received_at={latest.get('received_at')}; "
                    f"firmware={latest.get('firmware_version')}; "
                    f"DHT22={latest.get('dht22_status')}; MPU6050={latest.get('mpu6050_status')}"
                )

            capture_rows = (
                client.table("captures")
                .select("id,upload_status,image_path,storage_bucket", count="exact")
                .eq("device_id", device_id)
                .execute()
            )
            print(f"WW-ESP32-001 capture rows: {capture_rows.count or 0}")
            captures = capture_rows.data or []
            if captures:
                print(
                    "WW-ESP32-001 capture upload states: "
                    + ",".join(str(row.get("upload_status")) for row in captures)
                )
                stored = 0
                for capture in captures:
                    path = capture.get("image_path")
                    if capture.get("upload_status") != "uploaded" or not path:
                        continue
                    folder, filename = path.rsplit("/", 1)
                    objects = client.storage.from_(capture["storage_bucket"]).list(folder)
                    if any(item.get("name") == filename for item in (objects or [])):
                        stored += 1
                if any(row.get("upload_status") == "uploaded" for row in captures):
                    print(f"WW-ESP32-001 uploaded objects visible in private Storage: {stored}")
                job_rows = (
                    client.table("processing_jobs")
                    .select("status")
                    .in_("capture_id", [str(row["id"]) for row in captures])
                    .execute()
                    .data
                    or []
                )
                print(
                    "WW-ESP32-001 processing jobs: "
                    + (",".join(str(row.get("status")) for row in job_rows) or "none")
                )
            credential_rows = (
                client.table("device_credentials")
                .select("revoked_at,expires_at")
                .eq("device_id", rows[0]["id"])
                .execute()
                .data
                or []
            )
            now = datetime.now(timezone.utc)
            valid_credential_exists = False
            for item in credential_rows:
                expiry = item.get("expires_at")
                if expiry:
                    expiry = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
                if item.get("revoked_at") is None and (expiry is None or expiry > now):
                    valid_credential_exists = True
                    break
            print(f"WW-ESP32-001 usable credential: {'present' if valid_credential_exists else 'missing/expired/revoked'}")
            failed = failed or not valid_credential_exists
    except Exception as exc:
        failed = True
        print(f"WW-ESP32-001 lookup unavailable ({type(exc).__name__})")

    try:
        bucket = client.storage.get_bucket("wallwatch-images")
        is_private = not bool(bucket.get("public", True)) if isinstance(bucket, dict) else not bool(getattr(bucket, "public", True))
        print(f"wallwatch-images: readable; private={is_private}")
        failed = failed or not is_private
    except Exception as exc:
        failed = True
        print(f"wallwatch-images: unavailable ({type(exc).__name__})")

    for label, check, test_token in (
        (
            "device auth rejects invalid token",
            require_device,
            "wallwatch-readonly-invalid-device-token-" + "x" * 40,
        ),
        ("Supabase Auth rejects invalid user token", require_user, "x" * 64),
    ):
        try:
            check(HTTPAuthorizationCredentials(scheme="Bearer", credentials=test_token))
            failed = True
            print(f"{label}: UNEXPECTED ACCEPT")
        except HTTPException as exc:
            print(f"{label}: HTTP {exc.status_code}")
            failed = failed or exc.status_code != 401
        except Exception as exc:
            failed = True
            print(f"{label}: unavailable ({type(exc).__name__})")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
