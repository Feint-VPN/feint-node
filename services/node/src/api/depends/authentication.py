"""API-secret authentication dependencies."""

import hmac
import os

from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader

_DEFAULT_API_SECRET = "change-me-in-production"


def configured_api_secret() -> str | None:
    """Return the configured secret only when it is safe to accept."""
    expected = os.getenv("API_SECRET")
    if not expected or expected.strip() in ("", _DEFAULT_API_SECRET):
        return None
    return expected


def is_valid_api_secret(provided_secret: str | None) -> bool:
    """Return whether a caller supplied the configured API secret."""
    expected = configured_api_secret()
    if not expected or not provided_secret:
        return False
    return hmac.compare_digest(provided_secret.encode(), expected.encode())


async def verify_api_secret(
    x_api_secret: str | None = Depends(
        APIKeyHeader(name="X-API-Secret", auto_error=False)
    ),
) -> None:
    if is_valid_api_secret(x_api_secret):
        return
    if configured_api_secret() is None:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "API auth not configured"
        )
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid API secret")
