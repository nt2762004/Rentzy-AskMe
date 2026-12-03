from typing import Optional

from fastapi import Header, HTTPException, status

from app.core.config import settings
from app.core.token_store import security_token_store
from app.core.session_errors import SessionInvalid, SessionStoreUnavailable


ADMIN_SUBJECT = "password_admin_v2"


def generate_admin_token() -> str:
    """Issue a random, revocable admin token; only its hash is persisted."""
    token = security_token_store.issue("admin", ADMIN_SUBJECT, settings.ADMIN_TOKEN_TTL_SECONDS)
    try:
        security_token_store.activate_admin_token(token, settings.ADMIN_SESSION_IDLE_SECONDS)
    except Exception:
        security_token_store.revoke("admin", token)
        raise
    return token


def validate_admin_token(token: Optional[str]) -> bool:
    return bool(token and security_token_store.validate("admin", token, ADMIN_SUBJECT)
                and security_token_store.touch_admin_token(token, settings.ADMIN_SESSION_IDLE_SECONDS))


def revoke_admin_token(token: Optional[str]) -> None:
    security_token_store.deactivate_admin_token(token)
    security_token_store.revoke("admin", token)


def bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    if authorization.startswith("Bearer "):
        return authorization[7:].strip()
    return authorization.strip()


def verify_admin_access(authorization: Optional[str] = Header(default=None)) -> bool:
    """FastAPI dependency protecting every admin endpoint."""
    token = bearer_token(authorization)
    if not validate_admin_token(token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin authentication is required or has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return True


def issue_session_token(session_id: str) -> str:
    try:
        return security_token_store.issue("chat", session_id, settings.REDIS_TTL)
    except RuntimeError as exc:
        raise SessionStoreUnavailable() from exc


def validate_session_token(session_id: str, token: Optional[str]) -> bool:
    return security_token_store.validate("chat", token, session_id, strict=True)


def revoke_session_token(token: Optional[str]) -> None:
    security_token_store.revoke("chat", token)


def require_session_access(session_id: str, token: Optional[str]) -> None:
    if not settings.SESSION_AUTH_ENFORCED:
        return
    if not validate_session_token(session_id, token):
        raise SessionInvalid()
