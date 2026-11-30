from __future__ import annotations

import argparse
import hashlib
import re
import secrets
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT / "backend"))

from app.integrations.supabase import get_supabase_client  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Provision a WallWatch ESP32 device and print its token once."
    )
    parser.add_argument("--device-uid", required=True, help="Unique ID, 3-64 letters/digits/_/-")
    parser.add_argument("--display-name", default="WallWatch ESP32-CAM")
    parser.add_argument("--wall-id", default=None, help="Optional existing wall UUID")
    args = parser.parse_args()

    if not re.fullmatch(r"[A-Za-z0-9_-]{3,64}", args.device_uid):
        parser.error("--device-uid must contain 3-64 letters, numbers, underscores or hyphens")

    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    client = get_supabase_client()

    device_payload = {
        "device_uid": args.device_uid,
        "display_name": args.display_name,
        "hardware_model": "AI-Thinker-ESP32-CAM",
        "status": "provisioning",
    }
    if args.wall_id:
        device_payload["wall_id"] = args.wall_id

    inserted = client.table("devices").insert(device_payload).execute()
    if not inserted.data:
        raise RuntimeError("Supabase did not return the newly created device")
    device = inserted.data[0]

    try:
        client.table("device_credentials").insert(
            {
                "device_id": device["id"],
                "token_hash": token_hash,
                "token_prefix": token[:10],
            }
        ).execute()

        activated = (
            client.table("devices")
            .update({"status": "active"})
            .eq("id", device["id"])
            .eq("status", "provisioning")
            .execute()
        )
        if not activated.data:
            raise RuntimeError("Device credential created, but device activation did not complete")

    except Exception:
        # This script created this device just now; clean up only that new record.
        try:
            client.table("devices").delete().eq("id", device["id"]).execute()
        except Exception:
            pass
        raise

    print("\nDEVICE PROVISIONED")
    print(f"Device ID:  {device['id']}")
    print(f"Device UID: {device['device_uid']}")
    print("\nDEVICE TOKEN (shown once; copy it now):")
    print(token)
    print("\nThe database stores only the SHA-256 hash. Do not commit this token to Git.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
