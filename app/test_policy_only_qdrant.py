"""Chat retrieval uses Qdrant only for policy questions."""

from types import SimpleNamespace

from app.agents.overview import nodes as overview_nodes
from app.agents.support import nodes as support_nodes
from app.core.intents import is_policy_question
from app.graph import dialogue_graph as graph
from app.services.session import SessionService


def test_policy_classifier_keeps_product_price_out_of_policy_index():
    assert not is_policy_question("giá nhiu", "product_price")
    assert not is_policy_question("showroom ở đâu", "showroom_address")
    assert is_policy_question("hoàn cọc thế nào", "deposit_refund")


def test_overview_queries_qdrant_only_for_policy(monkeypatch):
    searches = []

    def fake_search(request):
        searches.append(request)
        return SimpleNamespace(results=[])

    monkeypatch.setattr(overview_nodes.search_service, "search_knowledge", fake_search)
    assert overview_nodes.retrieve_overview_knowledge_node({
        "message": "Showroom ở đâu?", "sub_intent": "showroom_address",
    }) == {"retrieved_chunks": [], "sources": []}
    assert searches == []

    overview_nodes.retrieve_overview_knowledge_node({
        "message": "Chính sách hoàn cọc thế nào?", "sub_intent": "deposit_refund",
    })
    assert len(searches) == 1


def test_membership_benefit_search_keeps_question_and_document_identity(monkeypatch):
    searches = []

    def fake_search(request):
        searches.append(request)
        return SimpleNamespace(results=[SimpleNamespace(
            chunk_id="chunk-1", content="Gói 20M: tặng phụ kiện",
            score=0.9, metadata=SimpleNamespace(
                document_title="Gói Hợp Tác", document_id="doc-1",
                record_id="record-1", source_url="",
            ),
        )])

    monkeypatch.setattr(overview_nodes.search_service, "search_knowledge", fake_search)
    result = overview_nodes.retrieve_overview_knowledge_node({
        "message": "gói nào được tặng phụ kiện", "sub_intent": "membership_info",
    })

    assert "phụ kiện" in searches[0].query
    assert "voucher" not in searches[0].query
    assert "Tài liệu: Gói Hợp Tác" in result["retrieved_chunks"][0]
    assert result["sources"][0]["document_title"] == "Gói Hợp Tác"


def test_membership_list_expands_summary_before_answering(monkeypatch):
    def item(index, content, *, document_id="summary", topic="Gói thành viên", content_type="table"):
        return SimpleNamespace(
            chunk_id=f"{document_id}-{index}", content=content, score=0.8,
            metadata=SimpleNamespace(
                document_id=document_id, document_title="Gói thành viên tổng hợp",
                record_id=None, source_url="", topic=topic, content_type=content_type,
            ),
        )

    summary = item(0, "Tóm tắt", content_type="summary")
    table = item(1, "| Gói 1.000.000 | Gói 2.000.000 | Gói 3.000.000 | Gói 4.000.000 |")
    irrelevant = item(0, "Thông tin chuyển khoản", document_id="payment", topic="Thanh toán")
    monkeypatch.setattr(
        overview_nodes.search_service, "search_knowledge",
        lambda request: SimpleNamespace(results=[summary, irrelevant]),
    )
    expanded_ids = []

    def expand(document_id):
        expanded_ids.append(document_id)
        return [summary, table]

    monkeypatch.setattr(overview_nodes.search_service, "get_document_chunks", expand)
    result = overview_nodes.retrieve_overview_knowledge_node({
        "message": "Các gói thành viên gồm những gì?", "sub_intent": "membership_info",
    })

    assert expanded_ids == ["summary"]
    assert len(result["retrieved_chunks"]) == 2
    assert all(f"Gói {amount}.000.000" in result["retrieved_chunks"][1] for amount in (1, 2, 3, 4))
    assert all("payment" != source["document_id"] for source in result["sources"])


def test_money_unit_is_a_system_instruction():
    from app.services.agent_instructions import OVERVIEW_SYSTEM_INSTRUCTION

    assert "1.000.000đ" in OVERVIEW_SYSTEM_INSTRUCTION
    assert "dấu chấm phân tách hàng nghìn" in OVERVIEW_SYSTEM_INSTRUCTION


def test_document_expansion_reads_active_chunks_in_source_order():
    from app.services.search import KnowledgeSearchService

    calls = []

    class Client:
        def scroll(self, **kwargs):
            calls.append(kwargs)
            def point(index):
                return SimpleNamespace(
                    id=f"point-{index}", payload={
                        "document_id": "doc-1", "document_title": "Gói tổng hợp",
                        "chunk_index": index, "content": f"Đoạn {index}",
                        "topic": "Gói thành viên", "source_url": "",
                        "updated_at": "2026-01-01", "approver": "Rentzy", "status": "active",
                    },
                )
            return ([point(2), point(0)], "next") if kwargs["offset"] is None else ([point(1)], None)

    chunks = KnowledgeSearchService(qdrant_client=Client()).get_document_chunks("doc-1")

    assert [item.metadata.chunk_index for item in chunks] == [0, 1, 2]
    assert [call["offset"] for call in calls] == [None, "next"]
    assert {condition.key: condition.match.value for condition in calls[0]["scroll_filter"].must} == {
        "status": "active", "document_id": "doc-1",
    }


def test_support_and_generic_nonpolicy_queries_skip_qdrant(monkeypatch):
    from app.services.search import search_service

    monkeypatch.setattr(search_service, "search_knowledge", lambda _: (_ for _ in ()).throw(AssertionError("no Qdrant")))
    monkeypatch.setattr(SessionService, "_init_redis", lambda self: None)
    monkeypatch.setattr(graph, "session_service", SessionService())

    assert support_nodes.retrieve_support_knowledge_node({
        "message": "kiểm tra đơn hàng", "sub_intent": "order_support",
    }) == {"retrieved_chunks": [], "sources": []}
    reply = graph.retrieve_knowledge_node({
        "session_id": "chat-no-policy-index", "message": "showroom ở đâu",
        "intent": "overview", "sub_intent": "showroom_address",
    })
    assert reply["sources"] == []
    assert graph.route_next_step({
        "intent": "overview", "secondary_intents": ["support"],
        "message": "showroom và hotline", "sub_intent": "showroom_address",
        "is_compound": True, "confidence": 1.0,
    }) == "overview_agent"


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

    # Even if raw results somehow reach build_rag_facts_and_sources, inactive/orphan docs are dropped.
    raw_items = [svc._point_to_item(pt) for pt in stale_points]
    facts, sources = build_rag_facts_and_sources(raw_items, include_doc_prefix=True)
    assert len(facts) == 1
    assert "Gói 3.900.000đ" in facts[0]
    assert [s["document_id"] for s in sources] == ["doc-active"]
    engine.dispose()
