import json

import pytest
from sqlalchemy import create_engine

from app.models.document import Base
from app.tasks.restore_sqlite_backup import RESTORE_TABLES, export_sqlite, verify_sqlite


def _write_manifest(path, *, count=0):
    path.write_text(
        json.dumps({"tables": {name: count for name in RESTORE_TABLES}}),
        encoding="utf-8",
    )


def test_export_builds_and_verifies_fresh_sqlite_database(tmp_path):
    source_path = tmp_path / "source.db"
    target_path = tmp_path / "target.db"
    manifest_path = tmp_path / "manifest.json"
    source_engine = create_engine(f"sqlite:///{source_path.as_posix()}")
    Base.metadata.create_all(source_engine)
    source_engine.dispose()
    _write_manifest(manifest_path)

    copied = export_sqlite(
        f"sqlite:///{source_path.as_posix()}",
        target_path,
        manifest_path,
        batch_size=10,
    )

    assert copied == {name: 0 for name in RESTORE_TABLES}
    assert verify_sqlite(target_path, manifest_path) == copied


def test_export_refuses_to_overwrite_existing_database(tmp_path):
    target_path = tmp_path / "target.db"
    target_path.write_bytes(b"keep-me")
    manifest_path = tmp_path / "manifest.json"
    _write_manifest(manifest_path)

    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        export_sqlite("sqlite://", target_path, manifest_path)

    assert target_path.read_bytes() == b"keep-me"
