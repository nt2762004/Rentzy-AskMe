"""Optional Meta webhook scaffold; router is mounted only when explicitly enabled."""

import hashlib
import hmac
import json
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response, status
from fastapi.responses import PlainTextResponse

from app.core.config import settings
from app.services.meta import meta_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/meta", tags=["Meta Webhook"])


@router.get("/webhook")
def verify_meta_webhook(
    request: Request,
    hub_mode: Optional[str] = Query(None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(None, alias="hub.challenge"),
):
    mode = hub_mode or request.query_params.get("hub.mode")
    supplied = hub_verify_token or request.query_params.get("hub.verify_token") or ""
    challenge = hub_challenge or request.query_params.get("hub.challenge") or ""
    expected = str(settings.META_VERIFY_TOKEN or "")
    if mode == "subscribe" and expected and hmac.compare_digest(supplied.strip(), expected.strip()):
        return PlainTextResponse(content=str(challenge), status_code=status.HTTP_200_OK)
    logger.warning("[MetaWebhook:Verify] Verification rejected")
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Verification rejected")


def _valid_signature(raw_body: bytes, signature: str) -> bool:
    secret = str(settings.META_APP_SECRET or "")
    if not secret or not signature:
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


@router.post("/webhook")
async def receive_meta_webhook(request: Request, background_tasks: BackgroundTasks):
    raw_body = await request.body()
    if not _valid_signature(raw_body, request.headers.get("X-Hub-Signature-256", "")):
        logger.warning("[MetaWebhook] Invalid request signature")
        return Response(content="INVALID_SIGNATURE", status_code=status.HTTP_401_UNAUTHORIZED)
    try:
        body: Dict[str, Any] = json.loads(raw_body)
    except Exception:
        return Response(content="INVALID_JSON", status_code=status.HTTP_400_BAD_REQUEST)

    if body.get("object") not in {"page", "instagram"}:
        return Response(content="IGNORED_EVENT", status_code=status.HTTP_200_OK)

    for entry in body.get("entry", []):
        for event in entry.get("messaging", []):
            if event.get("message", {}).get("is_echo"):
                continue
            sender_id = event.get("sender", {}).get("id")
            if not sender_id:
                continue
            message = event.get("message") or {}
            if "text" in message:
                user_text = message.get("text", "")
            elif "quick_reply" in message:
                user_text = (message.get("quick_reply") or {}).get("payload", "")
            else:
                postback = event.get("postback") or {}
                user_text = postback.get("payload") or postback.get("title", "")
            if str(user_text).strip():
                background_tasks.add_task(
                    meta_service.process_incoming_message,
                    str(sender_id),
                    str(user_text).strip(),
                )
    return Response(content="EVENT_RECEIVED", status_code=status.HTTP_200_OK)
