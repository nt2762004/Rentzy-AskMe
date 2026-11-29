"""Build the local SQLite fallback from a restored PostgreSQL backup.

The PostgreSQL archive remains the durable backup. This command copies the
non-customer tables listed in its manifest into a fresh SQLite database and
verifies the resulting row counts and SQLite integrity.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from sqlalchemy import MetaData, Table, create_engine, event, func, insert, select, text
from sqlalchemy.engine import Engine

from app.models.document import Base

# Register every current model before creating either database schema.
from app.models import consultation_export as _consultation_export  # noqa: F401
from app.models import drive_connection as _drive_connection  # noqa: F401
from app.models import product_visual_fingerprint as _product_visual_fingerprint  # noqa: F401
from app.models import qdrant_cleanup_job as _qdrant_cleanup_job  # noqa: F401
from app.models import rentzy_brand as _rentzy_brand  # noqa: F401
from app.models import visual_search_evaluation as _visual_search_evaluation  # noqa: F401


RESTORE_TABLES = (
    "documents",
    "document_chunks",
    "rentzy_brands",
    "rentzy_brand_aliases",
    "brand_sync_state",
    "product_visual_fingerprints",
    "visual_embedding_cache",
)


def _sqlite_engine(path: Path) -> Engine:
    engine = create_engine(f"sqlite:///{path.as_posix()}")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def _expected_counts(manifest_path: Path) -> dict[str, int]:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    tables = payload.get("tables")
    if not isinstance(tables, Mapping):
        raise ValueError("Backup manifest does not contain a tables mapping")
    missing = [name for name in RESTORE_TABLES if name not in tables]
    if missing:
        raise ValueError(f"Backup manifest is missing table counts: {', '.join(missing)}")
    return {name: int(tables[name]) for name in RESTORE_TABLES}


def prepare_source(source_url: str) -> None:
    """Create the current application schema before a data-only pg_restore."""
    engine = create_engine(source_url, pool_pre_ping=True)
    try:
        Base.metadata.create_all(engine)
    finally:
        engine.dispose()


def _portable_rows(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    portable: list[dict[str, Any]] = []
    for row in rows:
        portable.append(
            {
                key: bytes(value) if isinstance(value, memoryview) else value
                for key, value in row.items()
            }
        )
    return portable


def export_sqlite(
    source_url: str,
    target_path: Path,
    manifest_path: Path,
    *,
    batch_size: int = 500,
) -> dict[str, int]:
    """Copy manifest-approved tables into a new, verified SQLite database."""
    if target_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing database: {target_path}")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")

    expected = _expected_counts(manifest_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    source_engine = create_engine(source_url, pool_pre_ping=True)
    target_engine = _sqlite_engine(target_path)
    copied: dict[str, int] = {}

    try:
        Base.metadata.create_all(target_engine)
        source_metadata = MetaData()
        with source_engine.connect() as source, target_engine.begin() as target:
            for table_name in RESTORE_TABLES:
                source_table = Table(table_name, source_metadata, autoload_with=source_engine)
                target_table = Base.metadata.tables[table_name]
                column_names = [column.name for column in target_table.columns]
                missing_columns = [name for name in column_names if name not in source_table.c]
                if missing_columns:
                    raise ValueError(
                        f"Source table {table_name} is missing columns: {', '.join(missing_columns)}"
                    )

                result = source.execution_options(stream_results=True).execute(
                    select(*(source_table.c[name] for name in column_names))
                ).mappings()
                table_count = 0
                while True:
                    batch = result.fetchmany(batch_size)
                    if not batch:
                        break
                    values = _portable_rows(batch)
                    target.execute(insert(target_table), values)
                    table_count += len(values)
                copied[table_name] = table_count

        verify_sqlite(target_path, manifest_path)
        return copied
    except Exception:
        target_engine.dispose()
        if target_path.exists():
            target_path.unlink()
        raise
    finally:
        source_engine.dispose()
        target_engine.dispose()


def verify_sqlite(target_path: Path, manifest_path: Path) -> dict[str, int]:
    """Validate integrity, foreign keys, and manifest row counts."""
    if not target_path.is_file():
        raise FileNotFoundError(target_path)
    expected = _expected_counts(manifest_path)
    engine = _sqlite_engine(target_path)
    actual: dict[str, int] = {}
    try:
        with engine.connect() as connection:
            integrity = connection.execute(text("PRAGMA integrity_check")).scalar_one()
            if integrity != "ok":
                raise RuntimeError(f"SQLite integrity check failed: {integrity}")
            foreign_key_errors = connection.execute(text("PRAGMA foreign_key_check")).all()
            if foreign_key_errors:
                raise RuntimeError(f"SQLite foreign key check failed: {foreign_key_errors[:5]}")
            for table_name in RESTORE_TABLES:
                table = Base.metadata.tables[table_name]
                actual[table_name] = int(
                    connection.execute(select(func.count()).select_from(table)).scalar_one()
                )
    finally:
        engine.dispose()

    mismatches = {
        name: {"expected": expected[name], "actual": actual[name]}
        for name in RESTORE_TABLES
        if expected[name] != actual[name]
    }
    if mismatches:
        raise RuntimeError(f"SQLite row counts do not match manifest: {mismatches}")
    return actual


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)

    prepare = subcommands.add_parser("prepare-source", help="Create current schema in PostgreSQL")
    prepare.add_argument("--source-url", required=True)

    export = subcommands.add_parser("export", help="Copy restored PostgreSQL data into SQLite")
    export.add_argument("--source-url", required=True)
    export.add_argument("--target", required=True, type=Path)
    export.add_argument("--manifest", required=True, type=Path)
    export.add_argument("--batch-size", type=int, default=500)

    verify = subcommands.add_parser("verify", help="Verify an existing SQLite export")
    verify.add_argument("--target", required=True, type=Path)
    verify.add_argument("--manifest", required=True, type=Path)
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.command == "prepare-source":
        prepare_source(args.source_url)
        print(json.dumps({"status": "schema_ready"}))
    elif args.command == "export":
        counts = export_sqlite(
            args.source_url,
            args.target,
            args.manifest,
            batch_size=args.batch_size,
        )
        print(json.dumps({"status": "exported", "tables": counts}, sort_keys=True))
    else:
        counts = verify_sqlite(args.target, args.manifest)
        print(json.dumps({"status": "verified", "tables": counts}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
