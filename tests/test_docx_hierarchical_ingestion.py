import io

import docx
import pytest
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from fastapi.testclient import TestClient

from app.main import app
from app.core import auth as admin_auth
from app.schemas.knowledge import DocumentCreate, DocumentMetadata
from app.services.chunker import HierarchicalChunker, hierarchical_chunker
from app.services.docx_extractor import docx_extractor


client = TestClient(app)
DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


@pytest.fixture(autouse=True)
def authenticated_admin_client():
    token = admin_auth.generate_admin_token()
    client.headers.update({"Authorization": f"Bearer {token}"})
    yield
    admin_auth.revoke_admin_token(token)
    client.headers.pop("Authorization", None)


def _docx_bytes() -> bytes:
    document = docx.Document()
    document.add_heading("Rental policy", level=1)
    document.add_heading("Return process", level=2)
    document.add_paragraph("Return the rented item within three days.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _fake_document(document_id: str):
    from app.models.document import Document

    return Document(
        id=document_id,
        title="Rental policy",
        topic="Policy",
        sub_topic="Returns",
        record_id=f"RECORD-{document_id}",
        version="1.0",
        updated_at="2026-11-08",
        status="active",
        source_url="https://rentzy.vn",
        approver="Rentzy QA",
        content="Return policy",
    )


def test_docx_extractor_and_chunker_use_in_memory_document():
    extracted = docx_extractor.extract_from_file(
        _docx_bytes(),
        filename="policy.docx",
    )

    assert "Rental policy" in extracted.title
    assert "## Return process" in extracted.content
    assert "Return the rented item within three days." in extracted.content

    chunks = hierarchical_chunker.chunk_document("test-document", extracted)
    assert chunks
    assert any(
        "Return process" in chunk["metadata"].breadcrumb for chunk in chunks
    )
    assert any("within three days" in chunk["content"] for chunk in chunks)


def test_docx_table_with_dropdown_and_markdown_conversion():
    document = docx.Document()
    document.add_heading("Service table", level=1)
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Service"
    table.cell(0, 1).text = "Rule"
    table.cell(1, 0).text = "Standard rental"
    dropdown_xml = f"""
    <w:sdt {nsdecls('w')}>
        <w:sdtPr>
            <w:dropDownList>
                <w:listItem w:value="Three days"/>
                <w:listItem w:value="Five days"/>
            </w:dropDownList>
        </w:sdtPr>
        <w:sdtContent>
            <w:p><w:r><w:t>Three days</w:t></w:r></w:p>
        </w:sdtContent>
    </w:sdt>
    """
    table.cell(1, 1)._tc.append(parse_xml(dropdown_xml))

    buffer = io.BytesIO()
    document.save(buffer)
    extracted = docx_extractor.extract_from_file(
        buffer.getvalue(),
        filename="table.docx",
    )

    assert "| Service | Rule |" in extracted.content
    assert "| :--- | :--- |" in extracted.content
    assert "Standard rental" in extracted.content
    assert "Three days" in extracted.content


def test_chunker_flat_fallback_for_plain_text():
    metadata = DocumentMetadata(
        topic="General",
        source_url="https://rentzy.vn",
        updated_at="2026-11-08",
        approver="Rentzy QA",
    )
    document = DocumentCreate(
        title="Plain document",
        content="First paragraph.\n\nSecond paragraph.",
        metadata=metadata,
    )

    chunks = HierarchicalChunker(chunk_size=500).chunk_document(
        "plain-document",
        document,
    )

    assert chunks
    assert "First paragraph" in chunks[0]["content"]
    assert chunks[0]["metadata"].topic == "General"


def test_upload_docx_api_endpoint(monkeypatch):
    from app.services.ingestion import ingestion_service

    monkeypatch.setattr(
        ingestion_service,
        "ingest_document",
        lambda _db, _document: _fake_document("single-upload"),
    )

    response = client.post(
        "/api/v1/knowledge/upload-docx",
        files={"file": ("policy.docx", _docx_bytes(), DOCX_MIME)},
        data={"topic": "Policy", "approver": "Rentzy QA"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["document_id"] == "single-upload"


def test_upload_docx_api_rejects_invalid_extension():
    response = client.post(
        "/api/v1/knowledge/upload-docx",
        files={"file": ("test.pdf", b"fake pdf content", "application/pdf")},
    )

    assert response.status_code == 400


def test_upload_docx_batch_endpoint(monkeypatch):
    from app.services.ingestion import ingestion_service

    monkeypatch.setattr(
        ingestion_service,
        "ingest_document",
        lambda _db, _document: _fake_document("batch-upload"),
    )
    payload = _docx_bytes()

    response = client.post(
        "/api/v1/knowledge/upload-docx-batch",
        files=[
            ("files", ("first.docx", payload, DOCX_MIME)),
            ("files", ("second.docx", payload, DOCX_MIME)),
        ],
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["successful_count"] == 2
    assert body["failed_count"] == 0


def test_upload_docx_batch_partial_failure(monkeypatch):
    from app.services.ingestion import ingestion_service

    monkeypatch.setattr(
        ingestion_service,
        "ingest_document",
        lambda _db, _document: _fake_document("partial-upload"),
    )

    response = client.post(
        "/api/v1/knowledge/upload-docx-batch",
        files=[
            ("files", ("valid.docx", _docx_bytes(), DOCX_MIME)),
            ("files", ("invalid.pdf", b"pdf", "application/pdf")),
        ],
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["successful_count"] == 1
    assert body["failed_count"] == 1
    assert body["errors"][0]["filename"] == "invalid.pdf"
