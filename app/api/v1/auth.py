from typing import Optional

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import BaseModel, Field

from app.core.auth import (
    bearer_token,
    generate_admin_token,
    revoke_admin_token,
    validate_admin_token,
    verify_admin_password,
)

router = APIRouter(prefix="/auth", tags=["Admin Auth"])


class AdminLoginRequest(BaseModel):
    password: str = Field(..., description="Rentzy administrator password")


class AdminLoginResponse(BaseModel):
    success: bool
    token: str
    message: str


class AdminVerifyResponse(BaseModel):
    valid: bool
    message: str


@router.post("/admin-login", response_model=AdminLoginResponse)
def admin_login(req: AdminLoginRequest):
    if not verify_admin_password(req.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid administrator password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return AdminLoginResponse(
        success=True,
        token=generate_admin_token(),
        message="Administrator login succeeded",
    )


@router.get("/admin-verify", response_model=AdminVerifyResponse)
def admin_verify(authorization: Optional[str] = Header(default=None)):
    valid = validate_admin_token(bearer_token(authorization))
    return AdminVerifyResponse(
        valid=valid,
        message="Session is valid" if valid else "Session is invalid or expired",
    )


@router.post("/admin-logout")
def admin_logout(authorization: Optional[str] = Header(default=None)):
    revoke_admin_token(bearer_token(authorization))
    return {"success": True, "message": "Administrator logout succeeded"}
