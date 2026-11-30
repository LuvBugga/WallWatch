"""Process exactly one explicitly selected queue item, with a fail-closed preflight.

Stop every other worker before using this helper. The existing claim RPC is
oldest-job based and cannot target a capture; this script verifies that the
requested capture is the only eligible job before calling it once.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.integrations.supabase import get_supabase_client  # noqa: E402
from app.worker import LEASE_SECONDS, load_model_adapter, process_one  # noqa: E402


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def eligible_rows(rows: list[dict], now: datetime) -> list[dict]:
    eligible = []
    for row in rows:
        if int(row.get("attempt_count", 0)) >= int(row.get("max_attempts", 0)):
            continue
        available = _time(row.get("available_at"))
        if row.get("status") == "queued" and available and available <= now:
            eligible.append(row)
        elif row.get("status") == "processing":
            locked_at = _time(row.get("locked_at"))
            if locked_at and locked_at <= now - timedelta(seconds=LEASE_SECONDS):
                eligible.append(row)
    return sorted(eligible, key=lambda row: (row.get("available_at") or "", row.get("created_at") or ""))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-id", required=True, help="Expected capture UUID; no other eligible job may exist")
    args = parser.parse_args()

    client = get_supabase_client()
    rows = (
        client.table("processing_jobs")
        .select("id,capture_id,status,attempt_count,max_attempts,available_at,created_at,locked_at")
        .in_("status", ["queued", "processing"])
        .order("available_at")
        .order("created_at")
        .limit(1000)
        .execute()
        .data
        or []
    )
    if len(rows) == 1000:
        print("Refusing: queue preflight reached its 1000-row safety limit.", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    eligible = eligible_rows(rows, now)
    exhausted_side_effects = [
        row for row in rows
        if int(row.get("attempt_count", 0)) >= int(row.get("max_attempts", 0))
        and (
            (row.get("status") == "queued" and (_time(row.get("available_at")) or now) <= now)
            or (
                row.get("status") == "processing"
                and (_time(row.get("locked_at")) or now) <= now - timedelta(seconds=LEASE_SECONDS)
            )
        )
    ]
    if exhausted_side_effects:
        print("Refusing: claim RPC would also mark exhausted jobs failed.", file=sys.stderr)
        return 2
    if len(eligible) != 1 or str(eligible[0].get("capture_id")) != args.capture_id:
        print(
            "Refusing: expected the requested capture to be the only eligible job; "
            f"found {len(eligible)} eligible job(s). No job was claimed.",
            file=sys.stderr,
        )
        return 2

    print(f"Preflight passed for job {eligible[0]['id']} / capture {args.capture_id}.")
    adapter = load_model_adapter()
    try:
        claimed = process_one(adapter)
    finally:
        close = getattr(adapter, "close", None)
        if callable(close):
            close()
    if not claimed:
        print("Worker claimed no job; queue changed after preflight.", file=sys.stderr)
        return 1

    final = (
        client.table("processing_jobs")
        .select("id,status,last_error_code")
        .eq("id", eligible[0]["id"])
        .limit(1)
        .execute()
        .data
        or []
    )
    if not final or final[0].get("status") != "completed":
        print(f"One job attempt ended in status: {final[0].get('status') if final else 'missing'}", file=sys.stderr)
        return 1
    print(f"Completed exactly one job: {eligible[0]['id']} for capture {args.capture_id}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
