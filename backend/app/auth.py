from __future__ import annotations

import hmac
import time
from collections import deque
from typing import Annotated

from fastapi import Header, HTTPException, Request, status

from app.config import get_settings

AUTH_MAX_FAILURES_PER_MINUTE = 10
auth_failures_by_ip: dict[str, deque[float]] = {}


def client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_auth_rate_limit(ip: str) -> bool:
    """Returns False if rate-limited (>= 10 failures in the last 60s)."""
    now = time.monotonic()
    bucket = auth_failures_by_ip.get(ip)
    if not bucket:
        return True
    while bucket and (now - bucket[0]) > 60.0:
        bucket.popleft()
    return len(bucket) < AUTH_MAX_FAILURES_PER_MINUTE


def record_auth_failure(ip: str) -> None:
    now = time.monotonic()
    bucket = auth_failures_by_ip.setdefault(ip, deque())
    while bucket and (now - bucket[0]) > 60.0:
        bucket.popleft()
    bucket.append(now)


def extract_token(x_app_password: str | None, authorization: str | None) -> str:
    if x_app_password:
        return x_app_password.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def safe_passcode_match(provided: str, expected: str) -> bool:
    """UTF-8 byte digest comparison (never raises TypeError on non-ASCII characters)."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


async def verify_passcode(
    request: Request,
    x_app_password: Annotated[str | None, Header()] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    s = get_settings()
    if s.cloud_missing_password:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Cloud deployment detected without APP_PASSWORD. Set APP_PASSWORD in your "
                "service environment variables to unlock this instance and protect your API credits."
            ),
        )
    expected = s.app_password.strip()
    if not expected:
        return

    ip = client_ip(request)
    if not check_auth_rate_limit(ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed passcode attempts. Wait 60 seconds and try again.",
        )

    provided = extract_token(x_app_password, authorization)
    if not safe_passcode_match(provided, expected):
        record_auth_failure(ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Passcode required. Enter APP_PASSWORD to access this cloud instance.",
        )
