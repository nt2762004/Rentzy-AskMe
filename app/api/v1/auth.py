"""Named administrator authentication and owner-managed member accounts."""

import secrets
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.core.auth import (
    bearer_token, generate_admin_token, get_admin_account_by_token,
    require_drive_owner, revoke_admin_token,
)
from app.core.config import settings
from app.core.token_store import security_token_store
from app.db.postgres import SessionLocal, engine
from app.models.admin_account import AdminAccount
from app.services.admin_accounts import check_password, create_first_owner, hash_password, normalize_email

router = APIRouter(prefix="/auth", tags=["Admin Auth"])


class AdminLoginRequest(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(max_length=256)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        return normalize_email(value)


class AdminCreateRequest(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(min_length=16, max_length=256)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        return normalize_email(value)


class AdminGateRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


def _require_gate(x_admin_gate: Optional[str] = Header(default=None)) -> None:
    if not security_token_store.resolve("admin_gate", x_admin_gate):
        raise HTTPException(status_code=401, detail="Admin access password is required")


@router.post("/admin-gate")
def admin_gate(req: AdminGateRequest):
    expected = settings.ADMIN_PASSWORD or ""
    if not expected or not secrets.compare_digest(req.password, expected):
        raise HTTPException(status_code=401, detail="Invalid Admin access password")
    return {"gate_token": security_token_store.issue("admin_gate", "unlocked", settings.ADMIN_GATE_TTL_SECONDS)}


@router.get("/admin-setup-status", dependencies=[Depends(_require_gate)])
def admin_setup_status():
    if settings.is_production and engine.dialect.name != "postgresql":
        raise HTTPException(status_code=503, detail="Admin database unavailable")
    with SessionLocal() as db:
        return {"needs_setup": db.execute(select(AdminAccount.id).limit(1)).first() is None}


@router.post("/admin-setup", dependencies=[Depends(_require_gate)], status_code=201)
def admin_setup(req: AdminCreateRequest, x_admin_gate: Optional[str] = Header(default=None)):
    if settings.is_production and engine.dialect.name != "postgresql":
        raise HTTPException(status_code=503, detail="Admin database unavailable")
    if secrets.compare_digest(req.password, settings.ADMIN_PASSWORD or ""):
        raise HTTPException(status_code=422, detail="Personal password must differ from Admin access password")
    account = create_first_owner(req.email, req.password)
    if account is None:
        raise HTTPException(status_code=409, detail="Admin owner has already been created")
    try:
        token = generate_admin_token(account.id)
    except Exception:
        # The owner remains created; they can sign in after the active slot clears.
        raise
    security_token_store.revoke("admin_gate", x_admin_gate)
    return {"success": True, "token": token, "account": _public(account)}


def _public(account: AdminAccount) -> dict:
    return {"id": account.id, "email": account.email, "role": account.role, "active": account.active}


@router.post("/admin-login", dependencies=[Depends(_require_gate)])
def admin_login(req: AdminLoginRequest, x_admin_gate: Optional[str] = Header(default=None)):
    if settings.is_production and engine.dialect.name != "postgresql":
        raise HTTPException(status_code=503, detail="Admin database unavailable")
    with SessionLocal() as db:
        account = db.execute(select(AdminAccount).where(AdminAccount.email == normalize_email(req.email))).scalar_one_or_none()
        if not account or not account.active or not check_password(req.password, account.password_hash):
            raise HTTPException(status_code=401, detail="Invalid admin credentials")
        token = generate_admin_token(account.id)
        security_token_store.revoke("admin_gate", x_admin_gate)
        return {"success": True, "token": token, "account": _public(account)}


@router.get("/admin-verify")
def admin_verify(authorization: Optional[str] = Header(default=None)):
    account = get_admin_account_by_token(bearer_token(authorization))
    return {"valid": bool(account), "account": _public(account) if account else None}


@router.post("/admin-logout")
def admin_logout(authorization: Optional[str] = Header(default=None)):
    revoke_admin_token(bearer_token(authorization))
    return {"success": True}


@router.get("/admin-accounts")
def list_admin_accounts(_owner: AdminAccount = Depends(require_drive_owner)):
    with SessionLocal() as db:
        return [_public(account) for account in db.execute(select(AdminAccount).order_by(AdminAccount.created_at)).scalars()]


@router.post("/admin-accounts", status_code=201)
def create_admin_account(req: AdminCreateRequest, _owner: AdminAccount = Depends(require_drive_owner)):
    email = normalize_email(req.email)
    with SessionLocal() as db:
        if db.execute(select(AdminAccount.id).where(AdminAccount.email == email)).first():
            raise HTTPException(status_code=409, detail="Admin account already exists")
        account = AdminAccount(email=email, password_hash=hash_password(req.password), role="member")
        db.add(account)
        db.commit()
        return _public(account)


@router.post("/admin-accounts/{account_id}/disable")
def disable_admin_account(account_id: str, owner: AdminAccount = Depends(require_drive_owner)):
    if account_id == owner.id:
        raise HTTPException(status_code=400, detail="Owner cannot disable own account")
    with SessionLocal() as db:
        account = db.get(AdminAccount, account_id)
        if not account or account.role != "member":
            raise HTTPException(status_code=404, detail="Member not found")
        account.active = False
        db.commit()
        return _public(account)
