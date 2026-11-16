"""Admin-only connection management; the OAuth callback never trusts a bearer in the URL."""

import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from app.core.auth import bearer_token, require_admin_account, require_drive_owner
from app.models.admin_account import AdminAccount
from app.services import drive_oauth

router = APIRouter(prefix="/admin/drive", tags=["Admin Drive"])
COOKIE = "rentzy_drive_oauth_browser"
logger = logging.getLogger(__name__)


@router.get("/status")
def status(account: AdminAccount = Depends(require_admin_account)):
    return drive_oauth.status_for(account)


@router.post("/oauth/start")
def start(response: Response, account: AdminAccount = Depends(require_drive_owner), authorization: str = Header(default="")):
    try:
        url, nonce = drive_oauth.begin(account, bearer_token(authorization) or "")
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    response.set_cookie(COOKIE, nonce, max_age=600, httponly=True, secure=drive_oauth.settings.is_production,
                        samesite="lax", path="/api/v1/admin/drive/oauth/callback")
    return {"authorization_url": url}


@router.get("/oauth/callback")
def callback(request: Request, state: str = "", code: str = ""):
    try:
        drive_oauth.finish(state, request.cookies.get(COOKIE, ""), code)
        result = "connected"
    except Exception as exc:
        logger.warning("[DriveOAuth:CallbackFailed] reason=%s", str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
        result = "error"
    response = RedirectResponse(url=f"/admin?drive={result}", status_code=303)
    response.delete_cookie(COOKIE, path="/api/v1/admin/drive/oauth/callback")
    return response


@router.post("/disconnect")
def disconnect(account: AdminAccount = Depends(require_drive_owner)):
    try:
        drive_oauth.disconnect(account)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"connected": False}
