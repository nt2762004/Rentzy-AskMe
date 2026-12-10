"""Tests for admin image knowledge extraction, dual-view chunking, and upload endpoints."""

import io
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from app.core import auth as admin_auth
from app.main import app
from app.schemas.knowledge import DocumentCreate, DocumentMetadata
from app.services.chunker import HierarchicalChunker, hierarchical_chunker
from app.services.embedding_errors import EmbeddingQuotaExhausted
from app.services.image_extractor import ImageDataExtractor, image_extractor
from app.services.ingestion import ingestion_service
from app.services.llm import LLMServiceUnavailableError, llm_service

client = TestClient(app)


@pytest.fixture(autouse=True)
def authenticated_admin_client():
    token = admin_auth.generate_admin_token()
    client.headers.update({"Authorization": f"Bearer {token}"})
    yield
    admin_auth.revoke_admin_token(token)
    client.headers.pop("Authorization", None)


def _png_bytes(color: str = "white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _fake_document(document_id: str, *, title: str = "Gói thuê ưu đãi", chunks_count: int = 6):
    from app.models.document import Document, DocumentChunk

    doc = Document(
        id=document_id,
        title=title,
        topic="Gói thành viên",
        sub_topic="Gói ưu đãi",
        record_id="IMG-GOI-THUE-UU-DAI-ABCDEF",
        version="09.11.2026",
        updated_at="2026-11-09",
        status="active",
        source_url="https://rentzy.vn",
        approver="Rentzy Business Team",
        content="# Gói thuê ưu đãi",
    )
    doc.chunks = [
        DocumentChunk(
            id=f"c-{i}",
            document_id=document_id,
            chunk_index=i,
            content=f"chunk {i}",
            qdrant_point_id=f"p-{i}",
        )
        for i in range(chunks_count)
    ]
    return doc


def test_image_extractor_parses_comparison_grid_and_chunks_dual_view(monkeypatch):
    comparison_markdown = (
        "# GÓI THUÊ ƯU ĐÃI\n\n"
        "## Tổng quan\n"
        "Giá thuê được giảm so với thuê lẻ và trừ dần vào Gói tới hết. Thời hạn sử dụng gói: 2 năm.\n\n"
        "## Bảng so sánh\n"
        "| Tiêu chí | Gói 3.900.000 | Gói 4.900.000 | Gói 9.990.000 | Gói SPECIAL |\n"
        "| :--- | :--- | :--- | :--- | :--- |\n"
        "| Giảm toàn bộ đơn | 10% | 20% | 25% | Thiết kế riêng |\n"
        "| Giảm thêm đơn đầu | 400K | 500K | 1000K | Liên hệ tư vấn |\n"
        "| Voucher sinh nhật | Không có | 300K | 500K | Liên hệ tư vấn |\n\n"
        "## Gói 3.900.000\n"
        "- Đơn đầu tiên có tổng thuê lẻ tối đa 2.500.000đ; áp dụng mẫu giá thuê lẻ dưới 2.500.000đ.\n"
        "- Giảm 10% giá thuê lẻ toàn bộ đơn + giảm thêm 400K đơn đầu tiên.\n\n"
        "## Gói 4.900.000\n"
        "- Đơn đầu tiên có tổng thuê lẻ tối đa 3.500.000đ; áp dụng mẫu giá thuê lẻ dưới 3.500.000đ.\n"
        "- Giảm 20% giá thuê lẻ toàn bộ đơn + giảm thêm 500K đơn đầu tiên.\n"
        "- Tặng voucher sinh nhật 300K (thời hạn gói 2 năm).\n\n"
        "## Gói 9.990.000\n"
        "- Không giới hạn giá thuê lẻ.\n"
        "- Giảm 25% giá thuê lẻ toàn bộ đơn + giảm thêm 1000K đơn đầu tiên.\n"
        "- Tặng voucher sinh nhật 500K (thời hạn gói 2 năm).\n\n"
        "## Gói SPECIAL\n"
        "- Gói hấp dẫn nhất, được thiết kế riêng cho từng khách hàng.\n\n"
        "## Điều kiện chung áp dụng cho Gói thuê ưu đãi (3.900.000 / 4.900.000 / 9.990.000 / SPECIAL)\n"
        "- Thời hạn sử dụng gói: 2 năm.\n"
        "- Áp dụng tài khoản chính chủ theo Chính sách cho thuê tại Rentzy; gói không hoàn và quy đổi thành tiền.\n"
        "- Voucher sinh nhật áp dụng 01 lần đặt lịch và thuê nhận trả trong tháng sinh nhật, không áp dụng đơn đầu tiên, không cộng dồn ưu đãi, cần CCCD chính chủ.\n"
        "- Rentzy có quyền từ chối áp dụng gói nếu phát hiện tách đơn đầu tiên để hưởng ưu đãi."
    )

    monkeypatch.setattr(
        llm_service,
        "generate_content",
        lambda **_: SimpleNamespace(
            text=json.dumps(
                {
                    "title": "GÓI THUÊ ƯU ĐÃI",
                    "layout_type": "comparison_grid",
                    "suggested_topic": "Gói thành viên",
                    "sub_topic": "Gói ưu đãi",
                    "version": "Ver 09.11.2026",
                    "updated_at": None,
                    "markdown_content": comparison_markdown,
                    "warnings": ["Đã bỏ qua thanh công cụ Google Drive xung quanh ảnh chụp màn hình."],
                },
                ensure_ascii=False,
            )
        ),
    )

    result = image_extractor.extract_from_bytes(
        _png_bytes(),
        filename="goi-thue-uu-dai.png",
    )

    assert result.layout_type == "comparison_grid"
    assert result.document.title == "GÓI THUÊ ƯU ĐÃI"
    assert result.document.metadata.topic == "Gói thành viên"
    assert result.document.metadata.updated_at == "2026-11-09"
    assert result.document.metadata.version == "09.11.2026"
    assert result.document.metadata.record_id.startswith("IMG-GOI-THUE-UU-DAI-")
    assert len(result.warnings) == 1

    chunks = hierarchical_chunker.chunk_document("img-doc-1", result.document)
    assert any(c["metadata"].content_type == "table" and "| Gói 4.900.000 |" in c["content"] for c in chunks)
    assert any("Gói 4.900.000" in (c["metadata"].breadcrumb or "") and "300K" in c["content"] for c in chunks)
    common_chunks = [c for c in chunks if "Điều kiện chung" in (c["metadata"].section_title or "")]
    assert len(common_chunks) == 1
    assert "4.900.000" in common_chunks[0]["content"]
    assert "2 năm" in (common_chunks[0]["metadata"].key_terms or [])
    assert "voucher" in (common_chunks[0]["metadata"].key_terms or [])


def test_image_extractor_parses_policy_poster_with_shipping_terms(monkeypatch):
    poster_markdown = (
        "# PHÍ SHIP KHÁCH THANH TOÁN\n\n"
        "Toàn bộ phí ship khách hàng thanh toán; đối với đơn tỉnh đi nhà xe hoặc hỏa tốc, "
        "chiều đi Rentzy có thể hỗ trợ thanh toán hộ sau đó trừ cọc.\n\n"
        "## Ship nhà xe\n"
        "Bao gồm phí ship từ Rentzy đến nhà xe và phí từ nhà xe đến nơi thỏa thuận.\n\n"
        "## Trả hàng về từ nhà xe\n"
        "Quý khách chọn \"Giao nhận tận nơi\" để tránh tốn thêm phí đặt Grab về lại Rentzy và thủ tục nhà xe rắc rối.\n\n"
        "## Ship hỏa tốc\n"
        "Bao gồm phí ship từ Rentzy tới bưu cục và phí ship hỏa tốc từ bưu cục tới nơi thỏa thuận."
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
                    "sub_topic": "Phí vận chuyển",
                    "version": "1.0",
                    "updated_at": "2026-12-10",
                    "markdown_content": poster_markdown,
                    "warnings": [],
                },
                ensure_ascii=False,
            )
        ),
    )

    result = image_extractor.extract_from_bytes(_png_bytes("pink"), filename="phi-ship.jpg")
    chunks = hierarchical_chunker.chunk_document("img-doc-2", result.document)

    assert result.layout_type == "policy_poster"
    assert len(chunks) >= 3
    all_terms = {term for chunk in chunks for term in (chunk["metadata"].key_terms or [])}
    assert "nhà xe" in all_terms
    assert "giao nhận tận nơi" in all_terms
    assert "trừ cọc" in all_terms


def test_chunker_protects_markdown_table_mixed_with_intro_prose():
    doc = DocumentCreate(
        title="Bảng gói ưu đãi",
        content=(
            "# Bảng gói ưu đãi\n\n"
            "## Tổng quan và bảng\n"
            "Đoạn giới thiệu rất dài về nguyên tắc áp dụng gói thuê ưu đãi tại hệ thống Rentzy cho tất cả khách hàng thành viên mới và cũ.\n\n"
            "| Gói | Giảm đơn | Voucher |\n"
            "| :--- | :--- | :--- |\n"
            "| Gói 3.9M | 10% + 400K | Không |\n"
            "| Gói 4.9M | 20% + 500K | 300K |\n"
            "| Gói 9.99M | 25% + 1000K | 500K |"
        ),
        metadata=DocumentMetadata(
            topic="Gói thành viên",
            source_url="https://rentzy.vn",
            updated_at="2026-12-10",
            approver="Rentzy Business Team",
        ),
    )

    chunks = HierarchicalChunker(chunk_size=180).chunk_document("mixed-doc", doc)
    table_chunks = [c for c in chunks if "| Gói | Giảm đơn | Voucher |" in c["content"]]
    assert table_chunks
    assert "| Gói 9.99M | 25% + 1000K | 500K |" in table_chunks[0]["content"]


def test_extract_image_preview_endpoint_does_not_write_db_and_returns_chunks(monkeypatch):
    def fail_ingest(*_args, **_kwargs):
        pytest.fail("extract-image preview must not write to database or Qdrant")

    monkeypatch.setattr(ingestion_service, "ingest_document", fail_ingest)
    monkeypatch.setattr(
        llm_service,
        "generate_content",
        lambda **_: SimpleNamespace(
            text=json.dumps(
                {
                    "title": "PHÍ SHIP KHÁCH THANH TOÁN",
                    "layout_type": "policy_poster",
                    "suggested_topic": "Chính sách",
                    "markdown_content": "# PHÍ SHIP KHÁCH THANH TOÁN\n\n## Ship nhà xe\nKhách thanh toán phí ship.",
                    "warnings": [],
                },
                ensure_ascii=False,
            )
        ),
    )

    response = client.post(
        "/api/v1/knowledge/extract-image",
        files={"file": ("phi-ship.png", _png_bytes(), "image/png")},
        data={"topic": "Chính sách", "approver": "Rentzy QA", "hints": "Poster phí ship"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["layout_type"] == "policy_poster"
    assert body["total_chunks"] >= 1
    assert body["document"]["metadata"]["approver"] == "Rentzy QA"
    assert body["preview_chunks"][0]["clean_content"]


def test_upload_image_endpoint_ingests_and_maps_errors(monkeypatch):
    monkeypatch.setattr(
        llm_service,
        "generate_content",
        lambda **_: SimpleNamespace(
            text=json.dumps(
                {
                    "title": "GÓI THUÊ ƯU ĐÃI",
                    "layout_type": "comparison_grid",
                    "suggested_topic": "Gói thành viên",
                    "markdown_content": "# GÓI THUÊ ƯU ĐÃI\n\n## Gói 4.900.000\nGiảm 20% + 500K.",
                    "warnings": [],
                },
                ensure_ascii=False,
            )
        ),
    )
    monkeypatch.setattr(
        ingestion_service,
        "ingest_document",
        lambda _db, _doc, **_kwargs: _fake_document("img-upload-1", chunks_count=4),
    )
    monkeypatch.setattr(
        ingestion_service,
        "list_asset_metadata_by_document_ids",
        lambda _db, _ids, **_kwargs: {},
    )

    ok_res = client.post(
        "/api/v1/knowledge/upload-image",
        files={"file": ("goi-uu-dai.png", _png_bytes(), "image/png")},
    )
    assert ok_res.status_code == 200, ok_res.text
    assert ok_res.json()["document_id"] == "img-upload-1"
    assert ok_res.json()["total_chunks"] == 4

    bad_type = client.post(
        "/api/v1/knowledge/upload-image",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad_type.status_code == 400

    empty_file = client.post(
        "/api/v1/knowledge/upload-image",
        files={"file": ("empty.png", b"", "image/png")},
    )
    assert empty_file.status_code == 400

    monkeypatch.setattr(
        ingestion_service,
        "ingest_document",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            EmbeddingQuotaExhausted(quota_scope="embed", retry_after_seconds=30)
        ),
    )
    quota_res = client.post(
        "/api/v1/knowledge/upload-image",
        files={"file": ("goi-uu-dai.png", _png_bytes(), "image/png")},
    )
    assert quota_res.status_code == 429
    assert quota_res.json()["detail"]["reason"] == "embedding_quota_exhausted"

    monkeypatch.setattr(
        llm_service,
        "generate_content",
        lambda **_: (_ for _ in ()).throw(LLMServiceUnavailableError("unavailable")),
    )
    vlm_down = client.post(
        "/api/v1/knowledge/extract-image",
        files={"file": ("goi-uu-dai.png", _png_bytes(), "image/png")},
    )
    assert vlm_down.status_code == 503


def test_image_extractor_handles_low_text_illustration_without_error(monkeypatch):
    monkeypatch.setattr(
        llm_service,
        "generate_content",
        lambda **_: SimpleNamespace(
            text=json.dumps(
                {
                    "title": "Không gian thử đồ Showroom Quận 1",
                    "layout_type": "general",
                    "suggested_topic": "Chính sách",
                    "sub_topic": "Showroom",
                    "visual_summary": "Ảnh không gian phòng thử đồ tại showroom Rentzy.",
                    "markdown_content": "",
                    "warnings": [],
                },
                ensure_ascii=False,
            )
        ),
    )

    result = image_extractor.extract_from_bytes(_png_bytes("beige"), filename="showroom.jpg")

    assert result.document.title == "Không gian thử đồ Showroom Quận 1"
    assert "phòng thử đồ" in result.document.content
    assert any("ít chữ" in warning.lower() for warning in result.warnings)
