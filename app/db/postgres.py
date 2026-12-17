from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker, Session
from app.core.config import settings
from app.models.document import Base
from app.models.consultation_export import ConsultationExport  # noqa: F401
from app.models.drive_connection import DriveConnection  # noqa: F401
# Register catalog fingerprint metadata before Base.metadata.create_all().
from app.models.product_visual_fingerprint import ProductVisualFingerprint  # noqa: F401
from app.models.qdrant_cleanup_job import QdrantCleanupJob  # noqa: F401
from app.models.rentzy_brand import BrandSyncState, RentzyBrand, RentzyBrandAlias  # noqa: F401
from app.models.visual_search_evaluation import (  # noqa: F401
    VisualEmbeddingCache,
    VisualBenchmarkResult,
    VisualBenchmarkRun,
    VisualEvaluationCase,
)
from typing import Generator
import logging

import os
from pathlib import Path

logger = logging.getLogger(__name__)

# Production requires PostgreSQL; SQLite fallback is only for local development.
try:
    db_url = os.getenv("DATABASE_URL") or settings.DATABASE_URL
    if settings.is_production and not db_url.startswith(
        ("postgres://", "postgresql://", "postgresql+psycopg2://")
    ):
        raise ValueError("Production requires a PostgreSQL DATABASE_URL")
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif db_url.startswith("postgresql://") and "+psycopg2" not in db_url:
        db_url = db_url.replace("postgresql://", "postgresql+psycopg2://", 1)

    # Tối ưu cho Neon: loại bỏ channel_binding nếu có để tránh xung đột libpq cũ trên Linux
    if "channel_binding=require&" in db_url:
        db_url = db_url.replace("channel_binding=require&", "")
    elif "&channel_binding=require" in db_url:
        db_url = db_url.replace("&channel_binding=require", "")
    elif "?channel_binding=require" in db_url:
        db_url = db_url.replace("?channel_binding=require", "")

    connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    if "postgresql" in db_url:
        connect_args["connect_timeout"] = 5
        connect_args.update({
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 5,
        })

    engine_kwargs = {
        "connect_args": connect_args,
        "pool_pre_ping": True,
        "pool_recycle": max(60, settings.DB_POOL_RECYCLE_SECONDS),
        "echo": False,
    }
    if "postgresql" in db_url:
        engine_kwargs["pool_size"] = settings.DB_POOL_SIZE
        engine_kwargs["max_overflow"] = settings.DB_MAX_OVERFLOW
    engine = create_engine(db_url, **engine_kwargs)
    # Verify the external database before reporting a successful connection.
    with engine.connect():
        pass
    logger.info("Kết nối thành công PostgreSQL!")
except Exception as e:
    if settings.is_production:
        raise RuntimeError("PostgreSQL is unavailable; refusing SQLite fallback in production") from e
    logger.warning(f"Không thể kết nối PostgreSQL ({e}). Tự động fallback sang SQLite local!")
    fallback_path = Path(settings.SQLITE_FALLBACK_PATH).expanduser().resolve()
    fallback_path.parent.mkdir(parents=True, exist_ok=True)
    sqlite_url = f"sqlite:///{fallback_path.as_posix()}"
    engine = create_engine(
        sqlite_url,
        connect_args={"check_same_thread": False},
        echo=False
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

from sqlalchemy import inspect

def init_postgres_db() -> None:
    """Khởi tạo bảng trong Database (Postgres hoặc SQLite fallback) nếu chưa tồn tại."""
    try:
        inspector = inspect(engine)
        if inspector.has_table("documents"):
            columns = [col["name"] for col in inspector.get_columns("documents")]
            if "record_id" not in columns:
                raise RuntimeError("Database schema requires a manual migration; refusing to drop tables")
    except Exception as e:
        if settings.is_production or isinstance(e, RuntimeError):
            raise
        logger.warning(f"Check schema warning: {e}")
    Base.metadata.create_all(bind=engine)
    _ensure_chunk_metadata_column(engine)


def _ensure_chunk_metadata_column(db_engine) -> None:
    """Add the nullable chunk metadata column to databases created before it existed."""
    inspector = inspect(db_engine)
    if not inspector.has_table("document_chunks"):
        return
    columns = {column["name"] for column in inspector.get_columns("document_chunks")}
    if "metadata_json" not in columns:
        statement = (
            "ALTER TABLE document_chunks ADD COLUMN IF NOT EXISTS metadata_json TEXT"
            if db_engine.dialect.name == "postgresql"
            else "ALTER TABLE document_chunks ADD COLUMN metadata_json TEXT"
        )
        try:
            with db_engine.begin() as connection:
                connection.execute(text(statement))
        except OperationalError:
            # Another startup process may have added the column after inspection.
            if "metadata_json" not in {
                column["name"] for column in inspect(db_engine).get_columns("document_chunks")
            }:
                raise

# Auto-ensure tables exist on module load
if not settings.is_production:
    try:
        init_postgres_db()
    except Exception as e:
        logger.warning(f"Auto init db warning: {e}")



def get_db() -> Generator[Session, None, None]:
    """Dependency lấy DB Session cho FastAPI."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
