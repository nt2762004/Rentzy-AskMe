import logging
import sys

# Đảm bảo UTF-8 trên Windows console (tránh lỗi charmap/UnicodeEncodeError với tiếng Việt & emoji)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from app.core.config import settings
from app.core.observability import RequestObservabilityMiddleware, configure_logging

# Structured logs remain readable by collectors and never inspect request bodies.
configure_logging(
    settings.LOG_LEVEL,
    format_name=settings.LOG_FORMAT,
    environment=settings.ENVIRONMENT,
)
logger = logging.getLogger(__name__)

# Ẩn hoàn toàn log HTTP và warning từ các thư viện ngoài
import warnings
warnings.filterwarnings("ignore")

for noisy in [
    "httpx",
    "httpcore",
    "google_genai",
    "google.genai",
    "google_genai.models",
    "google",
    "sqlalchemy.engine",
    "urllib3",
    "asyncio",
    "uvicorn.access",
]:
    logging.getLogger(noisy).setLevel(logging.ERROR)

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.core.runtime_memory import log_process_memory
from app.api.v1.health import metrics as metrics_endpoint, router as health_router
from app.api.v1.knowledge import public_router as knowledge_public_router, router as knowledge_router
from app.api.v1.chat import router as chat_router
from app.api.v1.products import router as products_router
from app.api.v1.visual_evaluation import router as visual_evaluation_router
from app.api.v1.auth import router as auth_router
from app.api.v1.admin_drive import router as admin_drive_router
import asyncio
from app.db.postgres import init_postgres_db
from app.db.qdrant import init_qdrant_collection
from app.core.readiness import ReadinessMonitor, readiness_state
from app.core.session_errors import SessionError, session_error_response

@asynccontextmanager
async def lifespan(app: FastAPI):
    readiness_state.reset()
    export_task = asyncio.create_task(_run_export_worker())
    monitor_task = asyncio.create_task(ReadinessMonitor(readiness_state).run())
    # Khởi tạo Postgres & Qdrant Cloud dạng background task để Server mở Port lập tức (tránh Render Deploy Timeout)
    async def _init_services():
        logger.info("[Startup:Begin] Initializing managed services")
        log_process_memory(logger, "startup_begin")
        initialized = {"postgres": False, "qdrant": False}
        try:
            await asyncio.to_thread(init_postgres_db)
            initialized["postgres"] = True
            log_process_memory(logger, "postgres_ready")
        except Exception as e:
            logger.warning(f"[Lifespan Warning] Khởi tạo DB: {e}")
        try:
            await asyncio.to_thread(init_qdrant_collection)
            initialized["qdrant"] = True
            log_process_memory(logger, "qdrant_ready")
        except Exception as e:
            logger.warning(f"[Lifespan Warning] Khởi tạo Qdrant: {e}")
        if all(initialized.values()):
            try:
                from app.db.postgres import SessionLocal
                from app.services.vector_cleanup import vector_cleanup_service

                def drain_pending_vectors():
                    cleanup_db = SessionLocal()
                    try:
                        vector_cleanup_service.drain(cleanup_db)
                    finally:
                        cleanup_db.close()

                await asyncio.to_thread(drain_pending_vectors)
            except Exception as exc:
                logger.warning("[Startup:VectorCleanupPending] %s", exc)
        try:
            from app.services.catalog_fingerprint import catalog_fingerprint_service
            if settings.ENABLE_CATALOG_FINGERPRINT:
                await asyncio.to_thread(catalog_fingerprint_service.warm_cache)
            else:
                logger.info("[CatalogFingerprint:Skipped] ENABLE_CATALOG_FINGERPRINT=false")
            log_process_memory(logger, "fingerprint_cache_ready")
            if settings.CATALOG_SYNC_ON_STARTUP:
                from app.services.catalog_sync import catalog_sync_service
                await asyncio.to_thread(catalog_sync_service.sync_catalog)
        except Exception as e:
            logger.warning(f"[Lifespan Warning] Khởi tạo catalog fingerprint: {e}")
        try:
            from app.services.catalog_visual_retrieval import catalog_visual_retrieval_service
            await asyncio.to_thread(catalog_visual_retrieval_service.reload_from_cache)
            log_process_memory(logger, "catalog_matrix_ready")
            if settings.CATALOG_RETRIEVAL_SYNC_ON_STARTUP:
                await asyncio.to_thread(catalog_visual_retrieval_service.sync)
        except Exception as e:
            logger.warning(f"[Lifespan Warning] Khởi tạo catalog retrieval matrix: {e}")
        try:
            from app.services.rentzy_brands import rentzy_brand_service
            if settings.BRAND_SYNC_ON_STARTUP:
                await asyncio.to_thread(rentzy_brand_service.sync_new_brands)
        except Exception as e:
            logger.warning(f"[Lifespan Warning] Đồng bộ thương hiệu: {e}")

        log_process_memory(logger, "startup_complete")
        logger.info("[Startup:Complete] Managed services initialized")

    init_task = asyncio.create_task(_init_services())
    try:
        yield
    finally:
        for task in (init_task, monitor_task, export_task):
            task.cancel()
        await asyncio.gather(init_task, monitor_task, export_task, return_exceptions=True)


async def _run_export_worker():
    from app.services.consultation_export import export_worker
    await export_worker()


app = FastAPI(
    title=settings.PROJECT_NAME,
    openapi_url=None if settings.is_production else f"{settings.API_V1_STR}/openapi.json",
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None if settings.is_production else "/redoc",
    debug=settings.DEBUG,
    lifespan=lifespan
)

app.add_middleware(RequestObservabilityMiddleware)
app.add_exception_handler(SessionError, session_error_response)
app.add_api_route("/metrics", metrics_endpoint, include_in_schema=False)

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    allow_headers=["Accept", "Authorization", "Content-Type", "X-Rentzy-Session-Token"],
)

# Include routers
app.include_router(health_router, prefix=settings.API_V1_STR)
app.include_router(auth_router, prefix=settings.API_V1_STR)
app.include_router(admin_drive_router, prefix=settings.API_V1_STR)
app.include_router(knowledge_router, prefix=settings.API_V1_STR)
app.include_router(knowledge_public_router, prefix=settings.API_V1_STR)
app.include_router(chat_router, prefix=settings.API_V1_STR)
if settings.META_CHANNEL_ENABLED:
    from app.api.v1.meta_webhook import router as meta_router
    app.include_router(meta_router, prefix=settings.API_V1_STR)
app.include_router(products_router, prefix=settings.API_V1_STR)
app.include_router(visual_evaluation_router, prefix=settings.API_V1_STR)

from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import os

# Mount static files directory
static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

@app.get("/", operation_id="get_root_page")
@app.head("/", include_in_schema=False)
def root():
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {
        "message": f"Welcome to {settings.PROJECT_NAME}",
        "docs_url": "/docs",
        "health_check": f"{settings.API_V1_STR}/health"
    }

@app.get("/admin", operation_id="get_admin_page", summary="Giao diện quản lý Knowledge Base")
@app.head("/admin", include_in_schema=False)
def admin_page():
    admin_path = os.path.join(static_dir, "admin.html")
    if os.path.exists(admin_path):
        return FileResponse(admin_path)
    return {
        "message": "Admin interface is under construction.",
        "api_stats": f"{settings.API_V1_STR}/knowledge/stats"
    }

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=False)
