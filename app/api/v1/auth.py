"""Shared-password Admin login with independent, revocable sessions."""

import secrets
from typing import Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import bearer_token, generate_admin_token, revoke_admin_token, validate_admin_token
from app.core.config import settings

router = APIRouter(prefix="/auth", tags=["Admin Auth"])


class AdminLoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


@router.post("/admin-login")
def admin_login(req: AdminLoginRequest):
    expected = settings.ADMIN_PASSWORD or ""
    if not expected or not secrets.compare_digest(
        req.password.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="Invalid Admin password")
    try:
        token = generate_admin_token()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Admin session store unavailable") from exc
    return {"success": True, "token": token}


@router.get("/admin-verify")
def admin_verify(authorization: Optional[str] = Header(default=None)):
    return {"valid": validate_admin_token(bearer_token(authorization))}


@router.post("/admin-logout")
def admin_logout(authorization: Optional[str] = Header(default=None)):
    revoke_admin_token(bearer_token(authorization))
    return {"success": True}
