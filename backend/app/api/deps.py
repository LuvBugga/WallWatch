from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from supabase_auth.errors import AuthApiError

from app.integrations.supabase import get_supabase_client

logger = logging.getLogger(__name__)
bearer_scheme = HTTPBearer(auto_error=False)
user_bearer_scheme = HTTPBearer(auto_error=False, scheme_name="SupabaseUserBearer")


@dataclass(frozen=True)
class AuthenticatedDevice:
    id: str
    device_uid: str
    wall_id: str | None


@dataclass(frozen=True)
class AuthenticatedUser:
    id: str


def require_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(user_bearer_scheme),
) -> AuthenticatedUser:
    """Verify an end-user JWT with Supabase Auth (never with the device table)."""
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid user access token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized
    token = credentials.credentials.strip()
    if len(token) < 32 or len(token) > 8192:
        raise unauthorized
    try:
        response = get_supabase_client().auth.get_user(token)
        user = getattr(response, "user", None)
        if user is None and isinstance(response, dict):
            user = response.get("user")
        user_id = user.get("id") if isinstance(user, dict) else getattr(user, "id", None)
        if not user_id:
            raise unauthorized
        return AuthenticatedUser(id=str(user_id))
    except HTTPException:
        raise
    except AuthApiError as exc:
        if exc.status in {400, 401, 403, 404}:
            raise unauthorized from None
        logger.warning("Supabase Auth rejected verification request with status %s", exc.status)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="User authentication temporarily unavailable",
        ) from None
    except Exception:
        logger.exception("Supabase user-token verification failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="User authentication temporarily unavailable",
        ) from None


def require_device(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthenticatedDevice:
    """Authenticate an ESP32 using a random bearer token stored only as SHA-256."""
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid device credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized

    raw_token = credentials.credentials.strip()
    if len(raw_token) < 32 or len(raw_token) > 256:
        raise unauthorized

    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    try:
        client = get_supabase_client()
        credential_result = (
            client.table("device_credentials")
            .select("device_id,expires_at,revoked_at")
            .eq("token_hash", token_hash)
            .limit(1)
            .execute()
        )
        credential_rows = credential_result.data or []
        if not credential_rows:
            raise unauthorized

        credential = credential_rows[0]
        if credential.get("revoked_at") is not None:
            raise unauthorized

        expires_at = credential.get("expires_at")
        if expires_at:
            expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            if expiry <= datetime.now(timezone.utc):
                raise unauthorized

        device_result = (
            client.table("devices")
            .select("id,device_uid,wall_id,status")
            .eq("id", credential["device_id"])
            .eq("status", "active")
            .limit(1)
            .execute()
        )
        device_rows = device_result.data or []
        if not device_rows:
            raise unauthorized

        device = device_rows[0]
        return AuthenticatedDevice(
            id=str(device["id"]),
            device_uid=device["device_uid"],
            wall_id=str(device["wall_id"]) if device.get("wall_id") else None,
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Device authentication database check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Device authentication temporarily unavailable",
        ) from None
