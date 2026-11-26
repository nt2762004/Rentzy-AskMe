"""A slow image request must not prevent another tab from opening Admin."""

import asyncio
import threading
import time

import httpx
from fastapi import FastAPI

from app.api.v1 import products as products_api


def test_admin_page_responds_while_visual_search_is_running(monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def slow_catalog_agent(_agent_input):
        started.set()
        release.wait(timeout=3)
        return {"reply_message": "Đã tìm xong.", "products": []}

    monkeypatch.setattr(products_api, "require_session_access", lambda *_args: None)
    monkeypatch.setattr(products_api, "validate_and_process_image", lambda _raw: (b"image", "image/png"))
    monkeypatch.setattr(
        products_api,
        "parse_user_constraints",
        lambda _message: {"max_price": None, "size": None, "color": None, "category": None},
    )
    monkeypatch.setattr(products_api.session_service, "set_pending_visual_selection", lambda *_args: None)
    monkeypatch.setattr(products_api.session_service, "add_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(products_api, "run_catalog_agent", slow_catalog_agent)

    app = FastAPI()
    app.include_router(products_api.router, prefix="/api/v1")

    @app.get("/admin")
    def admin_page():
        return {"ready": True}

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            visual_request = asyncio.create_task(
                client.post(
                    "/api/v1/products/visual-search",
                    data={"session_id": "chat_concurrent"},
                    files={"image": ("sample.png", b"image", "image/png")},
                )
            )
            try:
                start = time.perf_counter()
                assert await asyncio.to_thread(started.wait, 3)
                admin_response = await client.get("/admin")
                elapsed = time.perf_counter() - start
                assert admin_response.status_code == 200
                assert elapsed < 1.5
            finally:
                release.set()
                visual_response = await visual_request
                assert visual_response.status_code == 200

    asyncio.run(exercise())
