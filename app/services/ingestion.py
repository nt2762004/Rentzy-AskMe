from sqlalchemy.orm import Session
from qdrant_client import QdrantClient
from qdrant_client.http import models
from app.models.document import Document, DocumentChunk
from app.models.qdrant_cleanup_job import QdrantCleanupJob
from app.schemas.knowledge import DocumentCreate, DocumentUpdate
from app.services.chunker import text_chunker
from app.services.embedder import embedding_service
from app.db.qdrant import get_qdrant_client
from app.core.config import settings
from app.services.vector_cleanup import vector_cleanup_service
from typing import List, Dict, Any, Optional
from dataclasses import dataclass
import json
import uuid
import logging
import time

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeleteOutcome:
    deleted_count: int
    cleanup_status: str


class IngestionService:
    def __init__(self, qdrant_client: Optional[QdrantClient] = None):
        self._client = qdrant_client

    @property
    def client(self) -> QdrantClient:
        if self._client is None:
            self._client = get_qdrant_client()
        return self._client

    def _delete_qdrant_points(
        self,
        point_ids: List[str],
        *,
        raise_on_error: bool,
    ) -> bool:
        """Delete points with bounded retry for cleanup/compensation paths."""
        clean_ids = list(dict.fromkeys(point_id for point_id in point_ids if point_id))
        if not clean_ids:
            return True
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                self.client.delete(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    points_selector=models.PointIdsList(points=clean_ids),
                )
                return True
            except Exception as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.25 * (2 ** attempt))
        if raise_on_error and last_error is not None:
            raise last_error
        logger.warning(
            "[KnowledgeIngestion:QdrantCleanupFailed] Points=%d Error=%s",
            len(clean_ids),
            last_error,
        )
        return False

    def ingest_document(self, db: Session, doc_create: DocumentCreate) -> Document:
        """Atomically replace one knowledge document with Qdrant compensation."""
        # Complete all fallible AI work before changing durable state. If Gemini
        # fails or runs out of quota, the previous document remains untouched.
        doc_id = str(uuid.uuid4())
        chunks = text_chunker.chunk_document(doc_id=doc_id, doc=doc_create)
        vectors: List[List[float]] = []
        if chunks:
            texts = [chunk["content"] for chunk in chunks]
            batch_size = 50
            for offset in range(0, len(texts), batch_size):
                vectors.extend(
                    embedding_service.generate_embeddings_batch(
                        texts[offset:offset + batch_size]
                    )
                )
            if len(vectors) != len(chunks):
                raise ValueError(
                    "Embedding count does not match chunk count: "
                    f"{len(vectors)} != {len(chunks)}"
                )

        existing_doc: Optional[Document] = None
        old_point_ids: List[str] = []
        if doc_create.metadata.record_id:
            existing_doc = (
                db.query(Document)
                .filter(Document.record_id == doc_create.metadata.record_id)
                .first()
            )
            if existing_doc:
                old_point_ids = [
                    point_id
                    for (point_id,) in (
                        db.query(DocumentChunk.qdrant_point_id)
                        .filter(DocumentChunk.document_id == existing_doc.id)
                        .all()
                    )
                    if point_id
                ]

        db_doc = Document(
            id=doc_id,
            title=doc_create.title,
            content=doc_create.content,
            record_id=doc_create.metadata.record_id,
            topic=doc_create.metadata.topic,
            sub_topic=doc_create.metadata.sub_topic,
            question=doc_create.metadata.question,
            answer=doc_create.metadata.answer,
            source_url=doc_create.metadata.source_url,
            updated_at=doc_create.metadata.updated_at,
            approver=doc_create.metadata.approver,
            version=doc_create.metadata.version,
            status=doc_create.metadata.status
        )
        db_chunks: List[DocumentChunk] = []
        qdrant_points: List[models.PointStruct] = []
        for chk, vector in zip(chunks, vectors):
            db_chunk = DocumentChunk(
                id=str(uuid.uuid4()),
                document_id=doc_id,
                chunk_index=chk["chunk_index"],
                content=chk["content"],
                qdrant_point_id=chk["point_id"],
            )
            db_chunks.append(db_chunk)
            m = chk["metadata"]
            clean_content = chk.get("clean_content") or chk["content"]
            payload = {
                "document_id": doc_id,
                "document_title": m.document_title or db_doc.title,
                "chunk_id": m.chunk_id,
                "chunk_index": chk["chunk_index"],
                "total_chunks": m.total_chunks,
                "prev_chunk_id": m.prev_chunk_id,
                "next_chunk_id": m.next_chunk_id,
                "section_title": m.section_title,
                "parent_section": m.parent_section,
                "heading_level": m.heading_level,
                "breadcrumb": m.breadcrumb,
                "content_type": m.content_type or "policy_rule",
                "content": clean_content,
                "key_terms": m.key_terms or [],
                "record_id": m.record_id,
                "topic": m.topic,
                "sub_topic": m.sub_topic,
                "target_audience": m.target_audience,
                "status": m.status,
                "version": m.version,
                "effective_date": m.effective_date or m.updated_at,
                "updated_at": m.updated_at,
                "approver": m.approver,
                "source_url": m.source_url,
                "question": m.question,
                "answer": m.answer,
            }
            detail_fields = (
                "chunk_id", "breadcrumb", "section_title", "parent_section",
                "heading_level", "content_type", "key_terms", "target_audience",
                "total_chunks", "prev_chunk_id", "next_chunk_id",
            )
            db_chunk.metadata_json = json.dumps(
                {field: payload[field] for field in detail_fields},
                ensure_ascii=False,
            )

            qdrant_points.append(models.PointStruct(
                id=chk["point_id"],
                vector=vector,
                payload=payload
            ))

        new_point_ids = [str(point.id) for point in qdrant_points]
        qdrant_attempted = False
        committed = False
        try:
            if existing_doc is not None:
                db.delete(existing_doc)
            db.add(db_doc)
            db.add_all(db_chunks)
            # Catch database/schema errors before the external Qdrant write.
            db.flush()

            if qdrant_points:
                qdrant_attempted = True
                self.client.upsert(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    points=qdrant_points,
                )

            db.commit()
            committed = True
        except Exception:
            if not committed:
                db.rollback()
            if qdrant_attempted:
                self._delete_qdrant_points(new_point_ids, raise_on_error=False)
            raise

        # Delete old vectors only after the replacement is durable. Cleanup
        # failure can leave stale recall points, but cannot destroy new data.
        if old_point_ids:
            new_point_id_set = set(new_point_ids)
            self._delete_qdrant_points(
                [point_id for point_id in old_point_ids if point_id not in new_point_id_set],
                raise_on_error=False,
            )

        db.refresh(db_doc)

        return db_doc

    def update_document_status(self, db: Session, doc_id: str, new_status: str) -> Optional[Document]:
        """Update PostgreSQL and Qdrant with compensation on database failure."""
        db_doc = db.query(Document).filter(Document.id == doc_id).first()
        if not db_doc:
            return None
        old_status = db_doc.status
        point_ids = [
            chunk.qdrant_point_id
            for chunk in db.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).all()
            if chunk.qdrant_point_id
        ]
        if point_ids:
            self.client.set_payload(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                payload={"status": new_status},
                points=point_ids,
            )
        try:
            db_doc.status = new_status
            db.commit()
            db.refresh(db_doc)
            return db_doc
        except Exception:
            db.rollback()
            if point_ids:
                try:
                    self.client.set_payload(
                        collection_name=settings.QDRANT_COLLECTION_NAME,
                        payload={"status": old_status},
                        points=point_ids,
                    )
                except Exception as compensation_error:
                    logger.critical(
                        "[KnowledgeStatus:CompensationFailed] Document=%s Error=%s",
                        doc_id,
                        compensation_error,
                    )
            raise
    def delete_document(self, db: Session, doc_id: str) -> Optional[DeleteOutcome]:
        """
        Xóa tài liệu khỏi PostgreSQL và xóa sạch các vector points liên quan khỏi Qdrant.
        """
        db_doc = db.query(Document).filter(Document.id == doc_id).first()
        if not db_doc:
            return None
        previous_status = db_doc.status

        chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).all()
        point_ids = list(dict.fromkeys(c.qdrant_point_id for c in chunks if c.qdrant_point_id))

        cleanup_job = None
        if point_ids:
            # Make stale vectors invisible before changing the source of truth.
            self.client.set_payload(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                payload={"status": "inactive"},
                points=point_ids,
            )
            cleanup_job = QdrantCleanupJob(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                point_ids=point_ids,
            )
            db.add(cleanup_job)

        db.delete(db_doc)
        try:
            db.commit()
        except Exception:
            db.rollback()
            if point_ids:
                try:
                    self.client.set_payload(
                        collection_name=settings.QDRANT_COLLECTION_NAME,
                        payload={"status": previous_status},
                        points=point_ids,
                    )
                except Exception as compensation_error:
                    logger.critical(
                        "[KnowledgeDelete:CompensationFailed] Document=%s Error=%s",
                        doc_id,
                        compensation_error,
                    )
            raise

        cleanup_status = "completed"
        if cleanup_job is not None:
            cleanup_status = (
                "completed"
                if vector_cleanup_service.process_job(db, cleanup_job, self.client)
                else "pending"
            )
            point_ids = []

        if point_ids:
            self.client.delete(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                points_selector=models.PointIdsList(points=point_ids)
            )

        return DeleteOutcome(deleted_count=1, cleanup_status=cleanup_status)

    def delete_documents_batch(self, db: Session, doc_ids: List[str]) -> DeleteOutcome:
        """
        Xóa hàng loạt tài liệu khỏi PostgreSQL và dọn sạch toàn bộ vector points liên quan trên Qdrant.
        """
        if not doc_ids:
            return DeleteOutcome(deleted_count=0, cleanup_status="completed")

        # 1. Thu thập toàn bộ qdrant_point_id của các tài liệu
        documents = db.query(Document).filter(Document.id.in_(doc_ids)).all()
        document_status = {document.id: document.status for document in documents}
        chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id.in_(doc_ids)).all()
        point_ids = list(dict.fromkeys(c.qdrant_point_id for c in chunks if c.qdrant_point_id))
        restore_groups: Dict[str, List[str]] = {}
        for chunk in chunks:
            if chunk.qdrant_point_id:
                restore_groups.setdefault(
                    document_status.get(chunk.document_id, "active"), []
                ).append(chunk.qdrant_point_id)

        cleanup_job = None
        if point_ids:
            self.client.set_payload(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                payload={"status": "inactive"},
                points=point_ids,
            )
            cleanup_job = QdrantCleanupJob(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                point_ids=point_ids,
            )
            db.add(cleanup_job)

        # 2. Xóa tài liệu khỏi PostgreSQL (cascade tự xóa DocumentChunk)
        deleted_count = db.query(Document).filter(Document.id.in_(doc_ids)).delete(synchronize_session=False)
        try:
            db.commit()
        except Exception:
            db.rollback()
            for previous_status, restore_ids in restore_groups.items():
                try:
                    self.client.set_payload(
                        collection_name=settings.QDRANT_COLLECTION_NAME,
                        payload={"status": previous_status},
                        points=list(dict.fromkeys(restore_ids)),
                    )
                except Exception as compensation_error:
                    logger.critical(
                        "[KnowledgeBatchDelete:CompensationFailed] Status=%s Error=%s",
                        previous_status,
                        compensation_error,
                    )
            raise

        cleanup_status = "completed"
        if cleanup_job is not None:
            cleanup_status = (
                "completed"
                if vector_cleanup_service.process_job(db, cleanup_job, self.client)
                else "pending"
            )
            point_ids = []

        # 3. Xóa vector points trên Qdrant Cloud theo batch
        if point_ids:
            try:
                self.client.delete(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    points_selector=models.PointIdsList(points=point_ids)
                )
            except Exception:
                pass

        return DeleteOutcome(
            deleted_count=deleted_count,
            cleanup_status=cleanup_status,
        )

    def update_document_content(self, db: Session, doc_id: str, doc_update: DocumentUpdate) -> Optional[Document]:
        """
        Cập nhật toàn diện nội dung hoặc metadata của tài liệu:
        - Tự động xóa các vector cũ trên Qdrant.
        - Cắt lại chunks mới theo cấu trúc phân cấp (Hierarchical Chunking).
        - Tính toán lại vector embedding và cập nhật đồng bộ lên Qdrant Cloud.
        """
        db_doc = db.query(Document).filter(Document.id == doc_id).first()
        if not db_doc:
            return None

        # 1. Cập nhật các trường cơ bản
        if doc_update.title is not None:
            db_doc.title = doc_update.title
        if doc_update.topic is not None:
            db_doc.topic = doc_update.topic
        if doc_update.sub_topic is not None:
            db_doc.sub_topic = doc_update.sub_topic
        if doc_update.approver is not None:
            db_doc.approver = doc_update.approver
        if doc_update.version is not None:
            db_doc.version = doc_update.version
        if doc_update.status is not None:
            db_doc.status = doc_update.status
        if doc_update.source_url is not None:
            db_doc.source_url = doc_update.source_url
        if doc_update.updated_at is not None:
            db_doc.updated_at = doc_update.updated_at

        content_changed = doc_update.content is not None and doc_update.content != db_doc.content
        if doc_update.content is not None:
            db_doc.content = doc_update.content

        # 2. Nếu nội dung hoặc tiêu đề thay đổi -> Re-chunk & Re-embed toàn bộ
        if content_changed or doc_update.title is not None:
            # Xóa các chunks cũ cả DB và Qdrant
            old_chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).all()
            old_point_ids = [c.qdrant_point_id for c in old_chunks]

            for c in old_chunks:
                db.delete(c)
            db.flush()

            if old_point_ids:
                try:
                    self.client.delete(
                        collection_name=settings.QDRANT_COLLECTION_NAME,
                        points_selector=models.PointIdsList(points=old_point_ids)
                    )
                except Exception as e:
                    logger.warning(f"Lỗi xóa vector cũ trên Qdrant ({e})")

            # Tạo DocumentCreate giả lập để chạy HierarchicalChunker
            from app.schemas.knowledge import DocumentMetadata, DocumentCreate
            meta = DocumentMetadata(
                record_id=db_doc.record_id,
                document_title=db_doc.title,
                topic=db_doc.topic,
                sub_topic=db_doc.sub_topic,
                status=db_doc.status,
                version=db_doc.version,
                updated_at=db_doc.updated_at,
                approver=db_doc.approver,
                source_url=db_doc.source_url,
                breadcrumb=f"[{db_doc.title}]",
                content_type="policy_rule",
            )
            doc_create = DocumentCreate(title=db_doc.title, content=db_doc.content, metadata=meta)

            # Cắt chunks mới
            new_chunks = text_chunker.chunk_document(doc_id=doc_id, doc=doc_create)
            qdrant_points = []

            if new_chunks:
                texts = [chk["content"] for chk in new_chunks]
                batch_size = 50
                vectors: List[List[float]] = []
                for i in range(0, len(texts), batch_size):
                    batch_texts = texts[i:i + batch_size]
                    vectors.extend(embedding_service.generate_embeddings_batch(batch_texts))

                if len(vectors) != len(new_chunks):
                    raise ValueError(f"Lỗi tạo vector: Số lượng vector ({len(vectors)}) không khớp với số lượng chunks ({len(new_chunks)})")

                for chk, vector in zip(new_chunks, vectors):
                    db_chunk = DocumentChunk(
                        id=str(uuid.uuid4()),
                        document_id=doc_id,
                        chunk_index=chk["chunk_index"],
                        content=chk["content"],
                        qdrant_point_id=chk["point_id"]
                    )
                    db.add(db_chunk)

                    m = chk["metadata"]
                    clean_content = chk.get("clean_content") or chk["content"]

                    payload = {
                        "document_id": doc_id,
                        "document_title": m.document_title or db_doc.title,
                        "chunk_id": m.chunk_id,
                        "chunk_index": chk["chunk_index"],
                        "total_chunks": m.total_chunks,
                        "prev_chunk_id": m.prev_chunk_id,
                        "next_chunk_id": m.next_chunk_id,
                        "section_title": m.section_title,
                        "parent_section": m.parent_section,
                        "heading_level": m.heading_level,
                        "breadcrumb": m.breadcrumb,
                        "content_type": m.content_type or "policy_rule",
                        "content": clean_content,
                        "key_terms": m.key_terms or [],
                        "record_id": m.record_id,
                        "topic": m.topic,
                        "sub_topic": m.sub_topic,
                        "target_audience": m.target_audience,
                        "status": m.status,
                        "version": m.version,
                        "effective_date": m.effective_date or m.updated_at,
                        "updated_at": m.updated_at,
                        "approver": m.approver,
                        "source_url": m.source_url,
                        "question": m.question,
                        "answer": m.answer,
                    }

                    qdrant_points.append(models.PointStruct(
                        id=chk["point_id"],
                        vector=vector,
                        payload=payload
                    ))

            if qdrant_points:
                self.client.upsert(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    points=qdrant_points
                )
        else:
            # Nếu chỉ đổi metadata (status, topic...), cập nhật payload các điểm hiện có
            chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).all()
            point_ids = [c.qdrant_point_id for c in chunks]
            if point_ids:
                payload_patch = {}
                if doc_update.status is not None:
                    payload_patch["status"] = doc_update.status
                if doc_update.topic is not None:
                    payload_patch["topic"] = doc_update.topic
                if doc_update.sub_topic is not None:
                    payload_patch["sub_topic"] = doc_update.sub_topic
                if doc_update.approver is not None:
                    payload_patch["approver"] = doc_update.approver
                if doc_update.version is not None:
                    payload_patch["version"] = doc_update.version

                if payload_patch:
                    self.client.set_payload(
                        collection_name=settings.QDRANT_COLLECTION_NAME,
                        payload=payload_patch,
                        points=point_ids
                    )

        db.commit()
        db.refresh(db_doc)
        return db_doc

    def get_collection_stats(self, db: Session) -> Dict[str, Any]:
        """Lấy số liệu thống kê thực tế giữa PostgreSQL và Qdrant Cloud."""
        total_docs = db.query(Document).count()
        active_docs = db.query(Document).filter(Document.status == "active").count()
        inactive_docs = db.query(Document).filter(Document.status == "inactive").count()
        total_chunks = db.query(DocumentChunk).count()

        qdrant_points = 0
        try:
            info = self.client.get_collection(settings.QDRANT_COLLECTION_NAME)
            qdrant_points = info.points_count
        except Exception as e:
            logger.warning(f"Không thể đọc stats từ Qdrant: {e}")

        return {
            "total_documents": total_docs,
            "active_documents": active_docs,
            "inactive_documents": inactive_docs,
            "total_chunks": total_chunks,
            "qdrant_points_count": qdrant_points,
            "collection_name": settings.QDRANT_COLLECTION_NAME,
        }

ingestion_service = IngestionService()
