"""Tests for PostgreSQL/SQLite knowledge image storage, active-only serving, and RAG sources."""

import io
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import auth as admin_auth
from app.db.postgres import get_db
from app.graph import dialogue_graph
from app.main import app
from app.models.document import Base, Document, DocumentAsset
from app.schemas.knowledge import ChunkMetadata, DocumentCreate, DocumentMetadata, SearchResponse, SearchResultItem
from app.services.image_extractor import optimize_image_for_storage
from app.services.ingestion import IngestionService, ingestion_service
from app.services.llm import llm_service


class _FakeQdrant:
    def __init__(self):
        self.points = {}
        self.fail_upsert = False

    def upsert(self, *, collection_name, points):
        if self.fail_upsert:
            raise RuntimeError("qdrant unavailable")
        for point in points:
            self.points[str(point.id)] = point

    def delete(self, *, collection_name, points_selector):
        for pid in points_selector.points:
            self.points.pop(str(pid), None)

    def retrieve(self, *, collection_name, ids, with_payload=False, with_vectors=False):
        return [self.points[str(pid)] for pid in ids if str(pid) in self.points]

    def set_payload(self, *, collection_name, payload, points):
        for pid in points:
            if str(pid) in self.points:
                self.points[str(pid)].payload.update(payload)


def _image_bytes(size=(2200, 1400), color="teal", fmt="PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format=fmt)
    return buf.getvalue()


def _doc(record_id="IMG-PACK-01", title="Gói thuê ưu đãi"):
    return DocumentCreate(
        title=title,
        content=f"# {title}\n\n## Tổng quan\nThời hạn sử dụng gói 2 năm.",
        metadata=DocumentMetadata(
            record_id=record_id,
            topic="Gói thành viên",
            updated_at="2026-11-09",
            approver="Rentzy Business Team",
            source_url="https://rentzy.vn",
        ),
    )


@pytest.fixture
def isolated_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    db = Session()
    try:
        yield db, Session
    finally:
        db.close()
        engine.dispose()


def test_optimize_image_for_storage_resizes_and_converts_to_webp():
    raw = _image_bytes(size=(2400, 1600), fmt="PNG")
    stored = optimize_image_for_storage(raw, filename="Goi_Uu_Dai.png", max_dimension=1600, quality=85)

    assert stored.mime_type == "image/webp"
    assert stored.filename == "Goi_Uu_Dai.webp"
    assert stored.width == 1600
    assert stored.height == 1066
    assert stored.size_bytes == len(stored.data)
    assert len(stored.sha256) == 64


def test_ingest_replaces_and_rolls_back_document_assets(monkeypatch, isolated_db):
    db, _ = isolated_db
    qdrant = _FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        lambda texts, **_: [[1.0, 0.0, 0.0] for _ in texts],
    )

    asset_v1 = optimize_image_for_storage(_image_bytes((400, 300), "red"), filename="v1.png")
    doc_v1 = service.ingest_document(db, _doc(title="V1"), assets=[asset_v1])
    assert db.query(DocumentAsset).filter_by(document_id=doc_v1.id).count() == 1
    urls = service.list_active_asset_urls_by_document_ids(db, [doc_v1.id])
    assert len(urls[doc_v1.id]) == 1
    assert urls[doc_v1.id][0].startswith("/api/v1/knowledge/assets/")

    # Replacing by same record_id replaces old assets cleanly via cascade.
    asset_v2 = optimize_image_for_storage(_image_bytes((400, 300), "blue"), filename="v2.png")
    doc_v2 = service.ingest_document(db, _doc(title="V2"), assets=[asset_v2])
    remaining_assets = db.query(DocumentAsset).all()
    assert len(remaining_assets) == 1
    assert remaining_assets[0].document_id == doc_v2.id
    assert remaining_assets[0].filename == "v2.webp"

    # Qdrant failure rolls back new document_assets cleanly.
    qdrant.fail_upsert = True
    asset_v3 = optimize_image_for_storage(_image_bytes((400, 300), "green"), filename="v3.png")
    with pytest.raises(RuntimeError, match="qdrant unavailable"):
        service.ingest_document(db, _doc(record_id="IMG-FAIL", title="Fail"), assets=[asset_v3])
    assert db.query(DocumentAsset).count() == 1


def test_asset_endpoints_enforce_active_only_for_public_and_admin_auth(monkeypatch, isolated_db):
    db, _ = isolated_db
    qdrant = _FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        lambda texts, **_: [[1.0, 0.0, 0.0] for _ in texts],
    )
    monkeypatch.setattr(
        llm_service,
        "generate_content",
        lambda **_: SimpleNamespace(
            text=json.dumps(
                {
                    "title": "PHÍ SHIP KHÁCH THANH TOÁN",
                    "layout_type": "policy_poster",
                    "suggested_topic": "Chính sách",
                    "markdown_content": "# PHÍ SHIP KHÁCH THANH TOÁN\n\n## Ship nhà xe\nKhách thanh toán.",
                    "warnings": [],
                },
                ensure_ascii=False,
            )
        ),
    )

    monkeypatch.setattr(ingestion_service, "_client", qdrant)

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)
    admin_token = admin_auth.generate_admin_token()
    try:
        headers = {"Authorization": f"Bearer {admin_token}"}
        res = client.post(
            "/api/v1/knowledge/ingest-with-assets",
            headers=headers,
            data={"document_json": _doc(record_id="IMG-API-1").model_dump_json()},
            files={"files": ("poster.png", _image_bytes((600, 400)), "image/png")},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        doc_id = body["document_id"]
        assert len(body["assets"]) == 1
        public_url = body["assets"][0]["url"]
        admin_url = f"/api/v1/knowledge/documents/{doc_id}/assets/{body['assets'][0]['id']}"

        # Details and list expose asset metadata cleanly.
        docs_res = client.get("/api/v1/knowledge/documents", headers=headers)
        assert docs_res.status_code == 200
        assert docs_res.json()[0]["total_assets"] == 1

        detail_res = client.get(f"/api/v1/knowledge/documents/{doc_id}", headers=headers)
        assert detail_res.status_code == 200
        assert detail_res.json()["assets"][0]["admin_url"] == admin_url

        # Public asset works while document is active (no admin header required).
        pub_ok = client.get(public_url)
        assert pub_ok.status_code == 200
        assert pub_ok.headers["content-type"].startswith("image/webp")

        # Switching to inactive blocks public access (404) while Admin Inspector endpoint still works.
        status_res = client.put(
            f"/api/v1/knowledge/documents/{doc_id}/status?new_status=inactive",
            headers=headers,
        )
        assert status_res.status_code == 200
        assert client.get(public_url).status_code == 404
        assert client.get(admin_url).status_code == 401
        assert client.get(admin_url, headers=headers).status_code == 200

        # Also test upload-image persists asset cleanly.
        direct_res = client.post(
            "/api/v1/knowledge/upload-image",
            headers=headers,
            files={"file": ("ship.png", _image_bytes((500, 500)), "image/png")},
        )
        assert direct_res.status_code == 200, direct_res.text
        assert len(direct_res.json()["assets"]) == 1
    finally:
        app.dependency_overrides.pop(get_db, None)
        admin_auth.revoke_admin_token(admin_token)


def test_retrieve_knowledge_node_attaches_active_asset_urls(monkeypatch, isolated_db):
    db, Session = isolated_db
    qdrant = _FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        lambda texts, **_: [[1.0, 0.0, 0.0] for _ in texts],
    )
    asset = optimize_image_for_storage(_image_bytes((400, 300)), filename="uu-dai.png")
    doc = service.ingest_document(db, _doc(record_id="IMG-RAG-1", title="Gói thuê ưu đãi"), assets=[asset])

    monkeypatch.setattr("app.db.postgres.SessionLocal", Session)
    monkeypatch.setattr(
        dialogue_graph.search_service,
        "search_knowledge",
        lambda _req: SearchResponse(
            query="gói thuê ưu đãi",
            total_results=1,
            results=[
                SearchResultItem(
                    chunk_id="chk-1",
                    content="[Bối cảnh: Gói thuê ưu đãi]\nThời hạn 2 năm.",
                    score=0.91,
                    metadata=ChunkMetadata(
                        document_id=doc.id,
                        document_title=doc.title,
                        chunk_index=0,
                        record_id=doc.record_id,
                        topic=doc.topic,
                        updated_at=doc.updated_at,
                        approver=doc.approver,
                        source_url=doc.source_url,
                    ),
                )
            ],
        ),
    )

    from app.agents.overview import nodes as overview_nodes

    monkeypatch.setattr(
        overview_nodes.search_service,
        "search_knowledge",
        lambda _req: SearchResponse(
            query="Chính sách gói thuê ưu đãi như thế nào?",
            total_results=1,
            results=[
                SearchResultItem(
                    chunk_id="chk-1",
                    content="[Bối cảnh: Gói thuê ưu đãi]\nThời hạn 2 năm.",
                    score=0.91,
                    metadata=ChunkMetadata(
                        document_id=doc.id,
                        document_title=doc.title,
                        chunk_index=0,
                        record_id=doc.record_id,
                        topic=doc.topic,
                        updated_at=doc.updated_at,
                        approver=doc.approver,
                        source_url=doc.source_url,
                    ),
                )
            ],
        ),
    )

    output = dialogue_graph.retrieve_knowledge_node(
        {
            "message": "Chính sách gói thuê ưu đãi như thế nào?",
            "intent": "overview",
            "session_id": "s1",
            "collect_evidence": True,
        }
    )
    overview_output = overview_nodes.retrieve_overview_knowledge_node(
        {
            "message": "Chính sách gói thuê ưu đãi như thế nào?",
            "sub_intent": "membership_info",
        }
    )

    assert output["sources"][0]["document_title"] == "Gói thuê ưu đãi"
    assert len(output["sources"][0]["asset_urls"]) == 1
    assert output["sources"][0]["asset_urls"][0].startswith("/api/v1/knowledge/assets/")
    assert overview_output["sources"][0]["asset_urls"] == output["sources"][0]["asset_urls"]


def test_ingest_with_assets_skip_image_and_image_only_modes(monkeypatch, isolated_db):
    from app.models.document import DocumentChunk
    from app.services.chunker import hierarchical_chunker

    db, _ = isolated_db
    qdrant = _FakeQdrant()
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        lambda texts, **_: [[1.0, 0.0, 0.0] for _ in texts],
    )
    monkeypatch.setattr(ingestion_service, "_client", qdrant)

    # 1. Verify chunker preserves content_type="image_asset" in image-only mode.
    image_only_doc = DocumentCreate(
        title="Bản đồ showroom Rentzy",
        content="bản đồ đường đi showroom quận 1 gửi xe",
        metadata=DocumentMetadata(
            record_id="IMG-ONLY-1",
            topic="Showroom",
            updated_at="2026-12-10",
            approver="Rentzy QA",
            source_url="https://rentzy.vn",
            content_type="image_asset",
        ),
    )
    chunks = hierarchical_chunker.chunk_document("doc-img-only", image_only_doc)
    assert len(chunks) == 1
    assert chunks[0]["metadata"].content_type == "image_asset"
    assert "showroom" in chunks[0]["clean_content"]

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)
    admin_token = admin_auth.generate_admin_token()
    try:
        headers = {"Authorization": f"Bearer {admin_token}"}

        # 2. Skip-image (keep text only, omit files): stores document & chunks without DocumentAsset.
        text_only_res = client.post(
            "/api/v1/knowledge/ingest-with-assets",
            headers=headers,
            data={"document_json": _doc(record_id="TEXT-ONLY-1", title="Nội dung chỉ chữ").model_dump_json()},
        )
        assert text_only_res.status_code == 200, text_only_res.text
        assert text_only_res.json()["assets"] == []
        assert db.query(DocumentAsset).count() == 0

        # 3. Skip-text (image-only) without image file must return 400.
        bad_img_only = client.post(
            "/api/v1/knowledge/ingest-with-assets",
            headers=headers,
            data={"document_json": image_only_doc.model_dump_json()},
        )
        assert bad_img_only.status_code == 400

        # 4. Skip-text with image file stores 1 DocumentAsset + 1 index chunk tagged image_asset.
        good_img_only = client.post(
            "/api/v1/knowledge/ingest-with-assets",
            headers=headers,
            data={"document_json": image_only_doc.model_dump_json()},
            files={"files": ("map.png", _image_bytes((500, 400)), "image/png")},
        )
        assert good_img_only.status_code == 200, good_img_only.text
        body = good_img_only.json()
        assert body["total_chunks"] == 1
        assert len(body["assets"]) == 1
        stored_chunk = db.query(DocumentChunk).filter_by(document_id=body["document_id"]).one()
        assert '"content_type": "image_asset"' in (stored_chunk.metadata_json or "")
    finally:
        app.dependency_overrides.pop(get_db, None)
        admin_auth.revoke_admin_token(admin_token)


def test_build_rag_facts_and_sources_handles_image_asset_safely(monkeypatch, isolated_db):
    from app.services.ingestion import build_rag_facts_and_sources

    db, Session = isolated_db
    qdrant = _FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        lambda texts, **_: [[1.0, 0.0, 0.0] for _ in texts],
    )
    asset = optimize_image_for_storage(_image_bytes((400, 300)), filename="showroom.png")
    doc = service.ingest_document(
        db,
        DocumentCreate(
            title="Bản đồ showroom",
            content="bản đồ đường đi showroom",
            metadata=DocumentMetadata(
                record_id="IMG-FACT-1",
                topic="Showroom",
                updated_at="2026-12-10",
                approver="Rentzy QA",
                source_url="https://rentzy.vn",
                content_type="image_asset",
            ),
        ),
        assets=[asset],
    )

    monkeypatch.setattr("app.db.postgres.SessionLocal", Session)
    item = SearchResultItem(
        chunk_id="chk-img",
        content="[Bối cảnh: Bản đồ showroom]\nbản đồ đường đi showroom",
        score=0.92,
        metadata=ChunkMetadata(
            document_id=doc.id,
            document_title=doc.title,
            chunk_index=0,
            content_type="image_asset",
            record_id=doc.record_id,
            topic=doc.topic,
            updated_at=doc.updated_at,
            approver=doc.approver,
            source_url=doc.source_url,
        ),
    )

    facts, sources = build_rag_facts_and_sources([item])
    assert len(facts) == 1
    assert "chỉ cung cấp hình ảnh minh họa" in facts[0]
    assert "bản đồ đường đi showroom" not in facts[0]
    assert len(sources[0]["asset_urls"]) == 1

    # When document becomes inactive (no active assets), omit stale image-only fact.
    service.update_document_status(db, doc.id, "inactive")
    inactive_facts, inactive_sources = build_rag_facts_and_sources([item])
    assert inactive_facts == []
    assert inactive_sources == []


def test_is_knowledge_image_request_distinguishes_topics_and_products():
    from app.core.intents import is_policy_question
    from app.services.knowledge_media_policy import is_knowledge_image_request

    assert is_knowledge_image_request("Cho mình xem ảnh gói thành viên với") is True
    assert is_knowledge_image_request("Gửi lại hình bảng giá ship đi tỉnh") is True
    assert is_knowledge_image_request("Có ảnh minh họa gói ưu đãi không?") is True
    assert is_knowledge_image_request("Gửi lại ảnh lúc nãy giúp mình") is True
    assert is_policy_question("Cho xem ảnh phí ship", sub_intent="general") is True

    assert is_knowledge_image_request("Đơn đầu tiên gói 4.900.000 áp dụng thế nào?") is False
    assert is_knowledge_image_request("Cho xem lại ảnh mẫu váy đỏ lúc nãy") is False
    assert is_knowledge_image_request("Tìm đầm giống qua ảnh này giúp mình") is False


def test_knowledge_media_policy_deduplicates_per_session_and_replays_active_assets(monkeypatch, isolated_db):
    from app.schemas.chat import SessionState
    from app.services.knowledge_media_policy import (
        POLICY_ON_REQUEST,
        TOPIC_MEDIA_POLICIES,
        apply_knowledge_media_policy,
    )

    db, Session = isolated_db
    qdrant = _FakeQdrant()
    service = IngestionService(qdrant)
    monkeypatch.setattr(
        "app.services.ingestion.embedding_service.generate_embeddings_batch",
        lambda texts, **_: [[1.0, 0.0, 0.0] for _ in texts],
    )
    asset = optimize_image_for_storage(_image_bytes((400, 300)), filename="ship.png")
    doc = service.ingest_document(
        db,
        DocumentCreate(
            title="Bảng phí ship Rentzy",
            content="Ship nội thành và đi tỉnh",
            metadata=DocumentMetadata(
                record_id="IMG-SHIP-1",
                topic="Shipping",
                updated_at="2026-12-10",
                approver="Rentzy QA",
                source_url="https://rentzy.vn",
            ),
        ),
        assets=[asset],
    )
    asset_url = IngestionService.list_active_asset_urls_by_document_ids(db, [doc.id])[doc.id][0]

    source = {
        "chunk_id": "chk-ship-1",
        "document_id": doc.id,
        "document_title": doc.title,
        "topic": doc.topic,
        "asset_urls": [asset_url],
    }
    evidence = [{
        "kind": "overview",
        "sub_intent": "receive_and_return",
        "knowledge_chunks": [
            "[Hình ảnh tham khảo: Bảng phí ship Rentzy] Tài liệu này chỉ cung cấp hình ảnh minh họa đính kèm bên dưới; "
            "hãy giới thiệu ngắn gọn để bạn xem ảnh, không tự suy đoán nội dung chữ không có trong ảnh."
        ],
        "sources": [dict(source)],
    }]

    # Already shown in session -> suppressed when user asks a follow-up question without requesting the image
    session = SessionState(
        session_id="s-policy",
        shown_knowledge_assets=[{
            "asset_url": asset_url,
            "document_id": doc.id,
            "document_title": doc.title,
            "topic": doc.topic,
        }],
    )
    filtered_sources, updated_evidence, newly_shown = apply_knowledge_media_policy(
        "Ship hỏa tốc tính phí thế nào?",
        [source],
        evidence,
        session,
        sub_intents=["receive_and_return"],
        db_session_factory=Session,
    )
    assert filtered_sources[0]["asset_urls"] == []
    assert newly_shown == []
    assert "knowledge_media_note" in updated_evidence[0]
    assert "đính kèm bên dưới" not in updated_evidence[0]["knowledge_chunks"][0]

    # Explicit replay without RAG returning assets -> restores active URL from DB
    replay_sources, replay_evidence, _ = apply_knowledge_media_policy(
        "Cho xem lại ảnh bảng phí ship",
        [],
        [{"kind": "overview", "sub_intent": "receive_and_return", "sources": []}],
        session,
        sub_intents=["receive_and_return"],
        db_session_factory=Session,
    )
    assert replay_sources[0]["asset_urls"] == [asset_url]
    assert any(item.get("kind") == "knowledge_image_replay" for item in replay_evidence)

    # Once marked inactive in DB, replay refuses stale asset URL
    service.update_document_status(db, doc.id, "inactive")
    blocked_sources, _, _ = apply_knowledge_media_policy(
        "Cho xem lại ảnh bảng phí ship",
        [],
        [{"kind": "overview", "sub_intent": "receive_and_return", "sources": []}],
        session,
        sub_intents=["receive_and_return"],
        db_session_factory=Session,
    )
    assert blocked_sources == []

    # Topic configured as on_request suppresses turn 1 unless user asks for image
    monkeypatch.setitem(TOPIC_MEDIA_POLICIES, "receive_and_return", POLICY_ON_REQUEST)
    fresh_session = SessionState(session_id="s-on-request")
    on_req_sources, _, on_req_new = apply_knowledge_media_policy(
        "Phí ship tính sao?",
        [source],
        evidence,
        fresh_session,
        sub_intents=["receive_and_return"],
        db_session_factory=Session,
    )
    assert on_req_sources[0]["asset_urls"] == []
    assert on_req_new == []
