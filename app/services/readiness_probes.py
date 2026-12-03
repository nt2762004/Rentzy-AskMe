"""Read-only probes with bounded connections to the application's backends."""

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy import create_engine, select, text
from sqlalchemy.pool import NullPool

from app.core.config import settings


def probe_database():
    from app.db.postgres import engine
    from app.models.document import Base

    if settings.is_production and engine.dialect.name != "postgresql":
        return False
    args = {"connect_timeout": 2, "options": "-c statement_timeout=2000 -c lock_timeout=2000"} if engine.dialect.name == "postgresql" else {"timeout": 2}
    probe_engine = create_engine(engine.url, poolclass=NullPool, connect_args=args)
    try:
        with probe_engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            # LIMIT 0 checks every required table and column without reading PII
            # or calling initialization/migration functions.
            for table in Base.metadata.sorted_tables:
                connection.execute(select(table).limit(0))
        return True
    finally:
        probe_engine.dispose()


def probe_redis():
    with Redis(host=settings.REDIS_HOST, port=settings.REDIS_PORT,
               password=settings.REDIS_PASSWORD or None, db=settings.REDIS_DB,
               socket_connect_timeout=2, socket_timeout=2,
               retry=Retry(NoBackoff(), 0)) as client:
        return bool(client.ping())


def probe_qdrant():
    from app.db.qdrant import get_qdrant_client

    client = get_qdrant_client(timeout=2)
    try:
        info = client.get_collection(settings.QDRANT_COLLECTION_NAME)
        vectors = info.config.params.vectors
        return (not isinstance(vectors, dict)
                and getattr(vectors, "size", None) == settings.EMBEDDING_DIMENSION
                and str(getattr(info, "status", "")).lower() in {"green", "yellow"})
    finally:
        client.close()
