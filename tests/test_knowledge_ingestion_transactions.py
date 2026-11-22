import asyncio
import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import UploadFile
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.api.v1.knowledge import get_document_details, upload_docx_batch
from app.db.postgres import _ensure_chunk_metadata_column
from app.models.document import Base, Document, DocumentChunk
from app.services.embedding_errors import EmbeddingQuotaExhausted
from app.services.ingestion import IngestionService


class FakeQdrant:
    def __init__(self):
        self.points = {}
        self.fail_upsert = False
        self.deleted_batches = []

    def upsert(self, *, collection_name, points):
        assert collection_name
        if self.fail_upsert:
            raise RuntimeError("qdrant unavailable")
        for point in points:
            self.points[str(point.id)] = point

    def delete(self, *, collection_name, points_selector):
        assert collection_name
        point_ids = [str(point_id) for point_id in points_selector.points]
        self.deleted_batches.append(point_ids)
        for point_id in point_ids:
            self.points.pop(point_id, None)


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _doc(record_id="DOC-TRANSACTION-1", title="Document version 1"):
    from app.schemas.knowledge import DocumentCreate, DocumentMetadata

    return DocumentCreate(
        title=title,
        content="# Policy\nCustomers may rent this item for three days.",
        metadata=DocumentMetadata(
            record_id=record_id,
            topic="policy",
            updated_at="2026-11-07",
            approver="Rentzy QA",
            source_url="https://rentzy.vn/policy",
        ),
    )


def _fake_vectors(texts, **_kwargs):
    return [[1.0, 0.0, 0.0] for _ in texts]


def test_embedding_failure_preserves_previous_document(monkeypatch, db_session):
    qdrant = FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        _fake_vectors,
    )
    original = service.ingest_document(db_session, _doc())
    original_id = original.id
    original_points = set(qdrant.points)

    def _quota(*_args, **_kwargs):
        raise EmbeddingQuotaExhausted(retry_after_seconds=3600, quota_scope="daily")

    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        _quota,
    )

    with pytest.raises(EmbeddingQuotaExhausted):
        service.ingest_document(db_session, _doc(title="Document version 2"))

    stored = db_session.query(Document).filter(Document.record_id == "DOC-TRANSACTION-1").all()
    assert [item.id for item in stored] == [original_id]
    assert stored[0].title == "Document version 1"
    assert set(qdrant.points) == original_points


def test_qdrant_failure_rolls_back_postgres(monkeypatch, db_session):
    qdrant = FakeQdrant()
    qdrant.fail_upsert = True
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        _fake_vectors,
    )

    with pytest.raises(RuntimeError, match="qdrant unavailable"):
        service.ingest_document(db_session, _doc())

    assert db_session.query(Document).count() == 0
    assert db_session.query(DocumentChunk).count() == 0


def test_postgres_commit_failure_compensates_qdrant(monkeypatch, db_session):
    qdrant = FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        _fake_vectors,
    )
    monkeypatch.setattr(db_session, "commit", lambda: (_ for _ in ()).throw(RuntimeError("commit failed")))

    with pytest.raises(RuntimeError, match="commit failed"):
        service.ingest_document(db_session, _doc())

    assert qdrant.points == {}
    assert qdrant.deleted_batches
    assert db_session.query(Document).count() == 0


def test_successful_replacement_removes_old_points_after_commit(monkeypatch, db_session):
    qdrant = FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        _fake_vectors,
    )
    old_doc = service.ingest_document(db_session, _doc())
    old_points = set(qdrant.points)

    new_doc = service.ingest_document(db_session, _doc(title="Document version 2"))

    assert new_doc.id != old_doc.id
    assert db_session.query(Document).count() == 1
    assert db_session.query(Document).one().title == "Document version 2"
    assert old_points.isdisjoint(set(qdrant.points))
    assert any(old_points.issubset(set(batch)) for batch in qdrant.deleted_batches)
    stored_chunk = db_session.query(DocumentChunk).filter_by(document_id=new_doc.id).one()
    assert stored_chunk.metadata_json
    assert '"content_type": "policy_rule"' in stored_chunk.metadata_json


def test_batch_quota_marks_current_and_remaining_files_pending(monkeypatch):
    files = [
        UploadFile(filename=f"{index}.docx", file=BytesIO(b"docx"))
        for index in range(3)
    ]
    fake_db = SimpleNamespace(rollback_calls=0)
    fake_db.rollback = lambda: setattr(fake_db, "rollback_calls", fake_db.rollback_calls + 1)
    extracted = _doc()
    monkeypatch.setattr(
        "app.api.v1.knowledge.docx_extractor.extract_from_file",
        lambda *_args, **_kwargs: extracted,
    )
    calls = []

    def _ingest(_db, _doc_create):
        calls.append(True)
        if len(calls) == 2:
            raise EmbeddingQuotaExhausted(retry_after_seconds=60, quota_scope="daily")
        return SimpleNamespace(
            id="doc-1",
            title="Title",
            topic="policy",
            sub_topic=None,
            record_id="record-1",
            status="active",
            chunks=[],
        )

    monkeypatch.setattr("app.api.v1.knowledge.ingestion_service.ingest_document", _ingest)

    result = asyncio.run(upload_docx_batch(files=files, db=fake_db))

    assert result["successful_count"] == 1
    assert result["failed_count"] == 0
    assert result["pending_count"] == 2
    assert [item["filename"] for item in result["pending"]] == ["1.docx", "2.docx"]
    assert result["stopped_reason"] == "embedding_quota_exhausted"
    assert fake_db.rollback_calls == 1


class MissingPointsQdrant:
    def retrieve(self, **_kwargs):
        return []


class FailingQdrant:
    def retrieve(self, **_kwargs):
        raise RuntimeError("qdrant unavailable")


def _details_for_chunk(monkeypatch, content, metadata_json=None, client=None):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(Document(
        id="doc-1", title="Rental policy", content=content,
        topic="policy", source_url="https://example.com/policy",
        updated_at="2026-11-22", approver="QA", status="active",
    ))
    db.add(DocumentChunk(
        id="chunk-1", document_id="doc-1", chunk_index=0,
        content=content, qdrant_point_id="point-1", metadata_json=metadata_json,
    ))
    db.commit()
    monkeypatch.setattr(
        "app.api.v1.knowledge.ingestion_service._client",
        client or MissingPointsQdrant(),
    )
    try:
        return get_document_details("doc-1", db=db)["chunks"][0]
    finally:
        db.close()
        engine.dispose()


def test_old_hierarchical_chunk_recovers_summary_when_point_is_missing(monkeypatch):
    chunk = _details_for_chunk(
        monkeypatch,
        "[Bối cảnh: Rental policy > 1. Tóm tắt nội dung chính]\nRental terms.",
    )
    assert chunk["content_type"] == "summary"
    assert chunk["breadcrumb"] == "Rental policy > 1. Tóm tắt nội dung chính"
    assert chunk["qdrant_status"] == "missing"


def test_stored_metadata_survives_qdrant_failure(monkeypatch):
    chunk = _details_for_chunk(
        monkeypatch,
        "Plain chunk content",
        metadata_json=json.dumps({"content_type": "faq", "breadcrumb": "FAQ"}),
        client=FailingQdrant(),
    )
    assert chunk["content_type"] == "faq"
    assert chunk["breadcrumb"] == "FAQ"
    assert chunk["qdrant_status"] == "unavailable"


def test_flat_chunk_without_metadata_is_not_mislabeled(monkeypatch):
    chunk = _details_for_chunk(monkeypatch, "Plain chunk content")
    assert chunk["content_type"] == "unknown"
    assert chunk["qdrant_status"] == "missing"


def test_metadata_column_migration_keeps_existing_rows():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE document_chunks (id TEXT PRIMARY KEY, content TEXT NOT NULL)"
        ))
        connection.execute(text(
            "INSERT INTO document_chunks (id, content) VALUES ('old', 'existing')"
        ))
    _ensure_chunk_metadata_column(engine)
    _ensure_chunk_metadata_column(engine)
    assert "metadata_json" in {
        column["name"] for column in inspect(engine).get_columns("document_chunks")
    }
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT content FROM document_chunks WHERE id = 'old'"
        )).scalar_one() == "existing"
    engine.dispose()
