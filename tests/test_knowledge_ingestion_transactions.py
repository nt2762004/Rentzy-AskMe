import json
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from fastapi import UploadFile
from qdrant_client.http.exceptions import UnexpectedResponse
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

    def retrieve(self, *, collection_name, ids, with_payload=False, with_vectors=False):
        assert collection_name
        return [self.points[str(pid)] for pid in ids if str(pid) in self.points]

    def set_payload(self, *, collection_name, payload, points):
        assert collection_name
        if getattr(self, "fail_set_payload", False):
            raise RuntimeError("qdrant unavailable")
        missing = [str(pid) for pid in points if str(pid) not in self.points]
        if missing:
            raise UnexpectedResponse(
                404,
                "Not Found",
                f'{{"status":{{"error":"Not found: No point with id {missing[0]} found"}}}}'.encode("utf-8"),
                httpx.Headers(),
            )
        for pid in points:
            self.points[str(pid)].payload.update(payload)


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

    result = upload_docx_batch(files=files, db=fake_db)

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


def test_delete_and_updates_tolerate_missing_qdrant_points(monkeypatch, db_session):
    from app.schemas.knowledge import DocumentUpdate

    qdrant = FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        _fake_vectors,
    )

    doc1 = service.ingest_document(db_session, _doc(record_id="DOC-MISSING-1", title="Policy 1"))
    doc2 = service.ingest_document(db_session, _doc(record_id="DOC-MISSING-2", title="Policy 2"))
    doc3 = service.ingest_document(db_session, _doc(record_id="DOC-PARTIAL-3", title="Policy 3"))

    # Wipe Qdrant points for doc1 and doc2; keep empty or partial for doc3.
    for chunk in db_session.query(DocumentChunk).filter(DocumentChunk.document_id.in_([doc1.id, doc2.id])).all():
        qdrant.points.pop(chunk.qdrant_point_id, None)

    doc3_chunks = db_session.query(DocumentChunk).filter_by(document_id=doc3.id).all()
    if len(doc3_chunks) > 1:
        qdrant.points.pop(doc3_chunks[0].qdrant_point_id, None)
        surviving_id = doc3_chunks[1].qdrant_point_id
    else:
        qdrant.points.pop(doc3_chunks[0].qdrant_point_id, None)
        surviving_id = None

    # 1. Tạm ngưng / Kích hoạt (status) vẫn thành công trên DB khi point trên Qdrant bị mất 404.
    updated_status = service.update_document_status(db_session, doc1.id, "inactive")
    assert updated_status is not None
    assert updated_status.status == "inactive"

    # 2. Sửa metadata (không sửa nội dung/tiêu đề) vẫn thành công và cập nhật các point còn sót trên Qdrant.
    updated_meta = service.update_document_content(
        db_session, doc3.id, DocumentUpdate(topic="updated_topic", approver="QA Lead")
    )
    assert updated_meta is not None
    assert updated_meta.topic == "updated_topic"
    if surviving_id is not None:
        assert qdrant.points[surviving_id].payload["topic"] == "updated_topic"

    # 3. Xóa lẻ (delete_document) và xóa hàng loạt (delete_documents_batch) thành công khi Qdrant mất point.
    outcome_single = service.delete_document(db_session, doc1.id)
    assert outcome_single is not None
    assert outcome_single.deleted_count == 1
    assert db_session.query(Document).filter_by(id=doc1.id).first() is None

    outcome_batch = service.delete_documents_batch(db_session, [doc2.id, doc3.id])
    assert outcome_batch.deleted_count == 2
    assert db_session.query(Document).count() == 0


def test_status_update_still_fails_on_non_404_qdrant_error(monkeypatch, db_session):
    qdrant = FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        _fake_vectors,
    )
    doc = service.ingest_document(db_session, _doc(record_id="DOC-ERR-1"))

    qdrant.fail_set_payload = True
    with pytest.raises(RuntimeError, match="qdrant unavailable"):
        service.update_document_status(db_session, doc.id, "inactive")

    assert db_session.query(Document).filter_by(id=doc.id).one().status == "active"


def test_status_sync_by_doc_id_and_reconcile_qdrant(monkeypatch, db_session):
    from qdrant_client.http import models

    class ScrollableFakeQdrant(FakeQdrant):
        def scroll(self, *, collection_name, scroll_filter=None, offset=None, limit=200, **_kwargs):
            assert collection_name
            target_ids = None
            if scroll_filter and getattr(scroll_filter, "must", None):
                for cond in scroll_filter.must:
                    if cond.key == "document_id":
                        if hasattr(cond.match, "value") and cond.match.value is not None:
                            target_ids = {str(cond.match.value)}
                        elif hasattr(cond.match, "any") and cond.match.any is not None:
                            target_ids = {str(v) for v in cond.match.any}
            matched = [
                pt for pt in self.points.values()
                if target_ids is None or str((pt.payload or {}).get("document_id") or "") in target_ids
            ]
            return matched[:limit], None

    qdrant = ScrollableFakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        _fake_vectors,
    )

    doc_keep = service.ingest_document(db_session, _doc(record_id="DOC-REC-1", title="Active Doc"))
    doc_off = service.ingest_document(db_session, _doc(record_id="DOC-REC-2", title="Inactive Doc"))

    # Add a stray point for doc_off (not tracked in DocumentChunk) plus an orphan point for a deleted doc.
    qdrant.points["stray-point-1"] = models.PointStruct(
        id="stray-point-1",
        vector=[1.0, 0.0, 0.0],
        payload={"document_id": doc_off.id, "status": "active", "content": "stray inactive chunk"},
    )
    qdrant.points["orphan-point-1"] = models.PointStruct(
        id="orphan-point-1",
        vector=[1.0, 0.0, 0.0],
        payload={"document_id": "deleted-doc-id", "status": "active", "content": "orphan chunk"},
    )

    # Toggle doc_off -> inactive must also flip stray-point-1 via document_id scroll lookup.
    service.update_document_status(db_session, doc_off.id, "inactive")
    assert qdrant.points["stray-point-1"].payload["status"] == "inactive"

    # Simulate Qdrant status drift on doc_keep and doc_off, then run reconcile_qdrant_with_db.
    for chunk in db_session.query(DocumentChunk).filter_by(document_id=doc_off.id).all():
        qdrant.points[chunk.qdrant_point_id].payload["status"] = "active"
    for chunk in db_session.query(DocumentChunk).filter_by(document_id=doc_keep.id).all():
        qdrant.points[chunk.qdrant_point_id].payload["status"] = "inactive"

    dry_summary = service.reconcile_qdrant_with_db(db_session, dry_run=True)
    assert dry_summary["synced_to_inactive"] >= 1
    assert dry_summary["synced_to_active"] >= 1
    assert dry_summary["orphan_points_deleted"] == 1
    assert "orphan-point-1" in qdrant.points

    summary = service.reconcile_qdrant_with_db(db_session, dry_run=False)
    assert summary["orphan_points_deleted"] == 1
    assert "orphan-point-1" not in qdrant.points
    for chunk in db_session.query(DocumentChunk).filter_by(document_id=doc_off.id).all():
        assert qdrant.points[chunk.qdrant_point_id].payload["status"] == "inactive"
    for chunk in db_session.query(DocumentChunk).filter_by(document_id=doc_keep.id).all():
        assert qdrant.points[chunk.qdrant_point_id].payload["status"] == "active"


def test_search_knowledge_and_rag_facts_block_inactive_and_orphan_db_docs(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.models.document import Base, Document
    from app.schemas.knowledge import SearchFilter, SearchRequest
    from app.services.ingestion import build_rag_facts_and_sources
    from app.services.search import KnowledgeSearchService

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, expire_on_commit=False)
    db = TestSession()
    try:
        db.add_all([
            Document(
                id="doc-active", title="Gói thuê ưu đãi mới", content="Gói 3.900.000",
                topic="Gói thành viên", source_url="https://rentzy.vn/new",
                updated_at="2026-12-10", approver="Rentzy", version="1.0", status="active",
            ),
            Document(
                id="doc-inactive", title="Gói Bạn Thân cũ", content="Gói 2.990.000",
                topic="Gói thành viên", source_url="https://rentzy.vn/old",
                updated_at="2026-11-01", approver="Rentzy", version="1.0", status="inactive",
            ),
        ])
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr("app.db.postgres.SessionLocal", TestSession)
    monkeypatch.setattr("app.services.search.embedding_service.generate_embedding", lambda _q: [0.1, 0.2, 0.3])

    def _point(pid, doc_id, title, content):
        return SimpleNamespace(
            id=pid,
            score=0.95,
            payload={
                "document_id": doc_id,
                "document_title": title,
                "chunk_index": 0,
                "content": content,
                "topic": "Gói thành viên",
                "source_url": "",
                "updated_at": "2026-12-10",
                "approver": "Rentzy",
                "status": "active",
            },
        )

    stale_points = [
        _point("p-inactive", "doc-inactive", "Gói Bạn Thân cũ", "Gói 2.990.000đ cũ đã tắt"),
        _point("p-orphan", "doc-deleted", "Gói đã xóa", "Nội dung cũ đã xóa"),
        _point("p-active", "doc-active", "Gói thuê ưu đãi mới", "Gói 3.900.000đ đang hiệu lực"),
    ]

    class StaleQdrant:
        def query_points(self, **_kwargs):
            return SimpleNamespace(points=stale_points)

        def scroll(self, **kwargs):
            target = next(c.match.value for c in kwargs["scroll_filter"].must if c.key == "document_id")
            return ([pt for pt in stale_points if pt.payload["document_id"] == target], None)

    svc = KnowledgeSearchService(qdrant_client=StaleQdrant())
    res = svc.search_knowledge(SearchRequest(query="các gói membership", top_k=1, filter=SearchFilter(status="active")))
    assert [item.metadata.document_id for item in res.results] == ["doc-active"]
    assert svc.get_document_chunks("doc-inactive") == []
    assert svc.get_document_chunks("doc-deleted") == []

    raw_items = [svc._point_to_item(pt) for pt in stale_points]
    facts, sources = build_rag_facts_and_sources(raw_items, include_doc_prefix=True)
    assert len(facts) == 1
    assert "Gói 3.900.000đ" in facts[0]
    assert [s["document_id"] for s in sources] == ["doc-active"]
    engine.dispose()
