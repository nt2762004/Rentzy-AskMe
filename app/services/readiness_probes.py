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
    is_postgres = engine.dialect.name == "postgresql"
    # Neon/PgBouncer rejects these timeouts in startup options. SET LOCAL is
    # transaction-scoped and cannot leak settings to the next pooled client.
    args = {"connect_timeout": 5} if is_postgres else {"timeout": 2}
    probe_engine = create_engine(engine.url, poolclass=NullPool, connect_args=args)
    try:
        with probe_engine.begin() as connection:
            if is_postgres:
                statements = [
                    "SET TRANSACTION READ ONLY",
                    "SET LOCAL statement_timeout = 2000",
                    "SET LOCAL lock_timeout = 2000",
                    "SELECT 1",
                ]
                # Compile only application-owned schema identifiers and LIMIT 0.
                # Send one batch: one round trip per table can exhaust a short
                # readiness budget even when a remote database is healthy.
                statements.extend(
                    str(select(table).limit(0).compile(
                        dialect=probe_engine.dialect,
                        compile_kwargs={"literal_binds": True},
                    ))
                    for table in Base.metadata.sorted_tables
                )
                connection.exec_driver_sql(";\n".join(statements))
            else:
                connection.execute(text("SELECT 1"))
                # No data reads or initialization/migration functions.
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
