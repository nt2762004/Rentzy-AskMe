from typing import Optional

from fastapi import Header, HTTPException, status

from app.core.config import settings
from app.core.token_store import security_token_store
from app.db.postgres import SessionLocal, engine
from app.models.admin_account import AdminAccount


def generate_admin_token(account_id: str) -> str:
    """Issue a random, revocable admin token; only its hash is persisted."""
    token = security_token_store.issue("admin", account_id, settings.ADMIN_TOKEN_TTL_SECONDS)
    try:
        if not security_token_store.claim_admin_session(token, settings.ADMIN_SESSION_IDLE_SECONDS):
            raise HTTPException(status_code=423, detail="Another Admin is currently signed in")
    except Exception:
        security_token_store.revoke("admin", token)
        raise
    return token


def validate_admin_token(token: Optional[str]) -> bool:
    return get_admin_account_by_token(token) is not None


def get_admin_account_by_token(token: Optional[str]) -> Optional[AdminAccount]:
    if settings.is_production and engine.dialect.name != "postgresql":
        return None
    account_id = security_token_store.resolve("admin", token)
    if not account_id or account_id == "admin":  # Reject every legacy shared-password token.
        return None
    if not security_token_store.touch_admin_session(token, settings.ADMIN_SESSION_IDLE_SECONDS):
        return None
    with SessionLocal() as db:
        account = db.get(AdminAccount, account_id)
        if not account or not account.active:
            security_token_store.release_admin_session(token)
            return None
        db.expunge(account)
        return account


def revoke_admin_token(token: Optional[str]) -> None:
    security_token_store.release_admin_session(token)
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


def require_admin_account(authorization: Optional[str] = Header(default=None)) -> AdminAccount:
    account = get_admin_account_by_token(bearer_token(authorization))
    if not account:
        raise HTTPException(status_code=401, detail="Admin authentication is required or has expired")
    return account


def require_drive_owner(authorization: Optional[str] = Header(default=None)) -> AdminAccount:
    account = require_admin_account(authorization)
    if account.role != "owner":
        raise HTTPException(status_code=403, detail="Only the Drive manager can change this connection")
    return account


def issue_session_token(session_id: str) -> str:
    return security_token_store.issue("chat", session_id, settings.REDIS_TTL)


def validate_session_token(session_id: str, token: Optional[str]) -> bool:
    return security_token_store.validate("chat", token, session_id)


def revoke_session_token(token: Optional[str]) -> None:
    security_token_store.revoke("chat", token)


def require_session_access(session_id: str, token: Optional[str]) -> None:
    if not settings.SESSION_AUTH_ENFORCED:
        return
    if not validate_session_token(session_id, token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing, invalid, or expired session capability",
        )
