from sqlalchemy.orm import Session
from qdrant_client import QdrantClient
from qdrant_client.http import models
from qdrant_client.http.exceptions import UnexpectedResponse
from app.models.document import Document, DocumentAsset, DocumentChunk
from app.models.qdrant_cleanup_job import QdrantCleanupJob
from app.schemas.knowledge import DocumentCreate, DocumentUpdate
from app.services.chunker import text_chunker
from app.services.embedder import embedding_service
from app.db.qdrant import get_qdrant_client
from app.core.config import settings
from app.services.vector_cleanup import vector_cleanup_service
from typing import List, Dict, Any, Optional, Sequence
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

    @staticmethod
    def _doc_ids_filter(doc_ids: Sequence[str]) -> Optional[models.Filter]:
        clean_ids = list(dict.fromkeys(str(doc_id) for doc_id in doc_ids if doc_id))
        if not clean_ids:
            return None
        match = (
            models.MatchValue(value=clean_ids[0])
            if len(clean_ids) == 1
            else models.MatchAny(any=clean_ids)
        )
        return models.Filter(must=[models.FieldCondition(key="document_id", match=match)])

    def _find_qdrant_point_ids_by_doc_ids(self, doc_ids: Sequence[str]) -> List[str]:
        """Collect all Qdrant point IDs carrying matching document_id payloads."""
        doc_filter = self._doc_ids_filter(doc_ids)
        if doc_filter is None or not hasattr(self.client, "scroll"):
            return []
        found: List[str] = []
        offset = None
        try:
            while True:
                page, offset = self.client.scroll(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    scroll_filter=doc_filter,
                    offset=offset,
                    limit=200,
                    with_payload=False,
                    with_vectors=False,
                )
                for point in page:
                    pid = getattr(point, "id", None)
                    if pid:
                        found.append(str(pid))
                if offset is None:
                    break
        except Exception as exc:
            if not self._is_qdrant_not_found(exc):
                logger.warning("[KnowledgeQdrant:ScrollByDocSkipped] error=%s", exc)
        return list(dict.fromkeys(found))

    @staticmethod
    def _is_qdrant_not_found(exc: Exception) -> bool:
        """Return True when Qdrant rejects a call because points or collection are missing (404)."""
        if isinstance(exc, UnexpectedResponse) and getattr(exc, "status_code", None) == 404:
            return True
        if getattr(exc, "status_code", None) == 404:
            return True
        message = str(exc).lower()
        return "404 (not found)" in message or "no point with id" in message

    def _set_payload_existing(
        self,
        point_ids: List[str],
        payload: Dict[str, Any],
    ) -> List[str]:
        """Update payload on Qdrant points, skipping IDs absent after a Qdrant reset (404)."""
        clean_ids = list(dict.fromkeys(str(point_id) for point_id in point_ids if point_id))
        if not clean_ids:
            return []
        try:
            self.client.set_payload(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                payload=payload,
                points=clean_ids,
            )
            return clean_ids
        except Exception as exc:
            if not self._is_qdrant_not_found(exc):
                raise

        try:
            existing_points = self.client.retrieve(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                ids=clean_ids,
                with_payload=False,
                with_vectors=False,
            )
        except Exception as retrieve_exc:
            if self._is_qdrant_not_found(retrieve_exc):
                logger.warning(
                    "[KnowledgePayload:CollectionMissing] Collection=%s Points=%d",
                    settings.QDRANT_COLLECTION_NAME,
                    len(clean_ids),
                )
                return []
            raise

        present_ids = list(dict.fromkeys(str(point.id) for point in existing_points if getattr(point, "id", None)))
        if not present_ids:
            logger.info(
                "[KnowledgePayload:NoExistingPoints] Collection=%s Missing=%d",
                settings.QDRANT_COLLECTION_NAME,
                len(clean_ids),
            )
            return []

        try:
            self.client.set_payload(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                payload=payload,
                points=present_ids,
            )
            return present_ids
        except Exception as retry_exc:
            if self._is_qdrant_not_found(retry_exc):
                return []
            raise

    def ingest_document(
        self,
        db: Session,
        doc_create: DocumentCreate,
        *,
        assets: Optional[Sequence[Any]] = None,
    ) -> Document:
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
                old_point_ids = list(dict.fromkeys(
                    old_point_ids + self._find_qdrant_point_ids_by_doc_ids([existing_doc.id])
                ))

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

        db_assets: List[DocumentAsset] = []
        for idx, asset in enumerate(assets or []):
            db_assets.append(
                DocumentAsset(
                    id=str(uuid.uuid4()),
                    document_id=doc_id,
                    filename=str(getattr(asset, "filename", "policy.webp"))[:255],
                    mime_type=str(getattr(asset, "mime_type", "image/webp"))[:50],
                    sha256=str(getattr(asset, "sha256", ""))[:64],
                    width=int(getattr(asset, "width", 0)),
                    height=int(getattr(asset, "height", 0)),
                    size_bytes=int(getattr(asset, "size_bytes", len(getattr(asset, "data", b"")))),
                    data=bytes(getattr(asset, "data", b"")),
                    display_order=idx,
                )
            )

        new_point_ids = [str(point.id) for point in qdrant_points]
        qdrant_attempted = False
        committed = False
        try:
            if existing_doc is not None:
                db.delete(existing_doc)
                db.flush()
            db.add(db_doc)
            db.add_all(db_chunks)
            if db_assets:
                db.add_all(db_assets)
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
        point_ids = list(dict.fromkeys(
            point_ids + self._find_qdrant_point_ids_by_doc_ids([doc_id])
        ))
        updated_ids = self._set_payload_existing(point_ids, {"status": new_status})
        try:
            db_doc.status = new_status
            db.commit()
            db.refresh(db_doc)
            return db_doc
        except Exception:
            db.rollback()
            if updated_ids:
                try:
                    self._set_payload_existing(updated_ids, {"status": old_status})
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
        point_ids = list(dict.fromkeys(
            [c.qdrant_point_id for c in chunks if c.qdrant_point_id]
            + self._find_qdrant_point_ids_by_doc_ids([doc_id])
        ))

        cleanup_job = None
        active_point_ids = self._set_payload_existing(point_ids, {"status": "inactive"})
        if active_point_ids:
            cleanup_job = QdrantCleanupJob(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                point_ids=active_point_ids,
            )
            db.add(cleanup_job)

        db.delete(db_doc)
        try:
            db.commit()
        except Exception:
            db.rollback()
            if active_point_ids:
                try:
                    self._set_payload_existing(active_point_ids, {"status": previous_status})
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
            active_point_ids = []

        if active_point_ids:
            self.client.delete(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                points_selector=models.PointIdsList(points=active_point_ids)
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
        point_ids = list(dict.fromkeys(
            [c.qdrant_point_id for c in chunks if c.qdrant_point_id]
            + self._find_qdrant_point_ids_by_doc_ids(doc_ids)
        ))
        restore_groups: Dict[str, List[str]] = {}
        for chunk in chunks:
            if chunk.qdrant_point_id:
                restore_groups.setdefault(
                    document_status.get(chunk.document_id, "active"), []
                ).append(chunk.qdrant_point_id)

        cleanup_job = None
        active_point_ids = self._set_payload_existing(point_ids, {"status": "inactive"})
        active_set = set(active_point_ids)
        if active_point_ids:
            cleanup_job = QdrantCleanupJob(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                point_ids=active_point_ids,
            )
            db.add(cleanup_job)

        # 2. Xóa tài liệu khỏi PostgreSQL (cascade tự xóa DocumentChunk)
        deleted_count = db.query(Document).filter(Document.id.in_(doc_ids)).delete(synchronize_session=False)
        try:
            db.commit()
        except Exception:
            db.rollback()
            for previous_status, restore_ids in restore_groups.items():
                target_restore_ids = [pid for pid in dict.fromkeys(restore_ids) if pid in active_set]
                if not target_restore_ids:
                    continue
                try:
                    self._set_payload_existing(target_restore_ids, {"status": previous_status})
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
            active_point_ids = []

        # 3. Xóa vector points trên Qdrant Cloud theo batch
        if active_point_ids:
            try:
                self.client.delete(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    points_selector=models.PointIdsList(points=active_point_ids)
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
            point_ids = list(dict.fromkeys(
                [c.qdrant_point_id for c in chunks if c.qdrant_point_id]
                + self._find_qdrant_point_ids_by_doc_ids([doc_id])
            ))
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
                    self._set_payload_existing(point_ids, payload_patch)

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

    def reconcile_qdrant_with_db(self, db: Session, *, dry_run: bool = False) -> Dict[str, Any]:
        """Synchronize Qdrant point statuses and prune orphan points against PostgreSQL."""
        docs = db.query(Document.id, Document.status).all()
        db_status_by_id = {row.id: row.status for row in docs}
        active_docs = sum(1 for st in db_status_by_id.values() if st == "active")
        inactive_docs = len(db_status_by_id) - active_docs

        total_points = 0
        orphan_ids: List[str] = []
        updates_by_status: Dict[str, List[str]] = {"active": [], "inactive": []}
        offset = None

        try:
            while True:
                page, offset = self.client.scroll(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    offset=offset,
                    limit=200,
                    with_payload=True,
                    with_vectors=False,
                )
                for point in page:
                    total_points += 1
                    pid = getattr(point, "id", None)
                    if not pid:
                        continue
                    payload = getattr(point, "payload", None) or {}
                    doc_id = str(payload.get("document_id") or "")
                    if not doc_id or doc_id not in db_status_by_id:
                        orphan_ids.append(str(pid))
                        continue
                    target_status = db_status_by_id[doc_id]
                    current_status = payload.get("status")
                    if current_status != target_status and target_status in updates_by_status:
                        updates_by_status[target_status].append(str(pid))
                if offset is None:
                    break
        except Exception as exc:
            if self._is_qdrant_not_found(exc):
                return {
                    "collection_name": settings.QDRANT_COLLECTION_NAME,
                    "collection_missing": True,
                    "total_qdrant_points": 0,
                    "active_documents": active_docs,
                    "inactive_documents": inactive_docs,
                    "synced_to_active": 0,
                    "synced_to_inactive": 0,
                    "orphan_points_deleted": 0,
                    "dry_run": dry_run,
                    "message": "Qdrant collection chưa tồn tại, chưa cần đồng bộ.",
                }
            raise

        if not dry_run:
            for target_status, point_ids in updates_by_status.items():
                for start in range(0, len(point_ids), 200):
                    self._set_payload_existing(point_ids[start:start + 200], {"status": target_status})
            for start in range(0, len(orphan_ids), 200):
                self._delete_qdrant_points(orphan_ids[start:start + 200], raise_on_error=True)

        synced_active = len(updates_by_status["active"])
        synced_inactive = len(updates_by_status["inactive"])
        deleted_orphans = len(orphan_ids)
        return {
            "collection_name": settings.QDRANT_COLLECTION_NAME,
            "collection_missing": False,
            "total_qdrant_points": total_points,
            "active_documents": active_docs,
            "inactive_documents": inactive_docs,
            "synced_to_active": synced_active,
            "synced_to_inactive": synced_inactive,
            "orphan_points_deleted": deleted_orphans,
            "dry_run": dry_run,
            "message": (
                f"Đã đồng bộ Qdrant: {synced_inactive} point -> inactive, "
                f"{synced_active} point -> active, xóa {deleted_orphans} vector thừa."
            ),
        }

    @staticmethod
    def list_asset_metadata_by_document_ids(
        db: Session,
        document_ids: Sequence[str],
        *,
        active_only: bool = False,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Load image asset metadata without pulling binary blobs."""
        clean_ids = list(dict.fromkeys(str(doc_id) for doc_id in document_ids if doc_id))
        if not clean_ids:
            return {}
        query = (
            db.query(
                DocumentAsset.id,
                DocumentAsset.document_id,
                DocumentAsset.filename,
                DocumentAsset.mime_type,
                DocumentAsset.width,
                DocumentAsset.height,
                DocumentAsset.size_bytes,
                DocumentAsset.display_order,
            )
            .join(Document, Document.id == DocumentAsset.document_id)
            .filter(DocumentAsset.document_id.in_(clean_ids))
        )
        if active_only:
            query = query.filter(Document.status == "active")
        rows = query.order_by(DocumentAsset.display_order.asc(), DocumentAsset.created_at.asc()).all()
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(row.document_id, []).append({
                "id": row.id,
                "filename": row.filename,
                "mime_type": row.mime_type,
                "width": row.width,
                "height": row.height,
                "size_bytes": row.size_bytes,
                "url": f"/api/v1/knowledge/assets/{row.id}",
            })
        return grouped

    @classmethod
    def list_active_asset_urls_by_document_ids(
        cls,
        db: Session,
        document_ids: Sequence[str],
    ) -> Dict[str, List[str]]:
        """Return public asset URLs for active knowledge documents."""
        meta_map = cls.list_asset_metadata_by_document_ids(db, document_ids, active_only=True)
        return {
            doc_id: [item["url"] for item in items if item.get("url")]
            for doc_id, items in meta_map.items()
        }


def load_document_status_map(db: Session, document_ids: Sequence[str]) -> tuple[Dict[str, str], bool]:
    """Return authoritative PostgreSQL statuses for document_ids and whether any docs exist."""
    clean_ids = list(dict.fromkeys(str(doc_id) for doc_id in document_ids if doc_id))
    has_any_docs = db.query(Document.id).limit(1).first() is not None
    if not clean_ids:
        return {}, has_any_docs
    rows = (
        db.query(Document.id, Document.status)
        .filter(Document.id.in_(clean_ids))
        .all()
    )
    return {row.id: row.status for row in rows}, has_any_docs


def is_document_allowed_by_db(
    document_id: str,
    status_by_id: Dict[str, str],
    has_any_docs: bool,
    *,
    expected_status: str = "active",
) -> bool:
    """Reject chunks whose document is non-active in DB or orphaned in a populated DB."""
    if not document_id:
        return not has_any_docs
    if document_id in status_by_id:
        return status_by_id[document_id] == expected_status
    if has_any_docs:
        return False
    return expected_status == "active"


def enrich_sources_with_active_assets(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach active PostgreSQL/SQLite image URLs onto RAG source items without breaking replies on DB errors."""
    doc_ids = list(dict.fromkeys(str(s.get("document_id") or "") for s in sources if s.get("document_id")))
    if not doc_ids:
        return sources
    asset_urls_by_doc: Dict[str, List[str]] = {}
    try:
        from app.db.postgres import SessionLocal

        asset_db = SessionLocal()
        try:
            asset_urls_by_doc = IngestionService.list_active_asset_urls_by_document_ids(
                asset_db, doc_ids
            )
        finally:
            asset_db.close()
    except Exception as exc:
        logger.warning("[KnowledgeAssets:LookupSkipped] error=%s", type(exc).__name__)
    for src in sources:
        doc_id = str(src.get("document_id") or "")
        src["asset_urls"] = asset_urls_by_doc.get(doc_id, [])
    return sources


def build_rag_facts_and_sources(
    results: Sequence[Any],
    *,
    include_doc_prefix: bool = False,
) -> tuple[List[str], List[Dict[str, Any]]]:
    """Build RAG facts and sources, filtering non-active DB documents and attaching active assets."""
    doc_ids = list(dict.fromkeys(
        str(getattr(item.metadata, "document_id", "") or "")
        for item in results
        if getattr(item.metadata, "document_id", None)
    ))
    status_by_id: Dict[str, str] = {}
    has_any_docs = False
    asset_urls_by_doc: Dict[str, List[str]] = {}
    if doc_ids:
        try:
            from app.db.postgres import SessionLocal

            asset_db = SessionLocal()
            try:
                status_by_id, has_any_docs = load_document_status_map(asset_db, doc_ids)
                active_ids = [
                    doc_id
                    for doc_id in doc_ids
                    if is_document_allowed_by_db(doc_id, status_by_id, has_any_docs, expected_status="active")
                ]
                asset_urls_by_doc = IngestionService.list_active_asset_urls_by_document_ids(
                    asset_db, active_ids
                )
            finally:
                asset_db.close()
        except Exception as exc:
            logger.warning("[KnowledgeRag:DbFilterSkipped] error=%s", type(exc).__name__)

    facts: List[str] = []
    filtered_sources: List[Dict[str, Any]] = []
    for item in results:
        doc_id = str(getattr(item.metadata, "document_id", "") or "")
        if has_any_docs or doc_id in status_by_id:
            if not is_document_allowed_by_db(doc_id, status_by_id, has_any_docs, expected_status="active"):
                continue

        document_title = (
            getattr(item.metadata, "document_title", None)
            or getattr(item.metadata, "document_id", None)
            or "Tài liệu Rentzy"
        ).replace("\n", " ").strip()[:160]
        src = {
            "chunk_id": item.chunk_id,
            "document_id": item.metadata.document_id,
            "document_title": document_title,
            "topic": getattr(item.metadata, "topic", None),
            "record_id": item.metadata.record_id,
            "score": item.score,
            "source_url": item.metadata.source_url,
            "content_type": getattr(item.metadata, "content_type", None),
            "asset_urls": asset_urls_by_doc.get(doc_id, []),
        }
        if getattr(item.metadata, "content_type", None) == "image_asset":
            if not src.get("asset_urls"):
                continue
            facts.append(
                f"[Hình ảnh tham khảo: {document_title}] Tài liệu này chỉ cung cấp hình ảnh minh họa đính kèm bên dưới; "
                "hãy giới thiệu ngắn gọn để bạn xem ảnh, không tự suy đoán nội dung chữ không có trong ảnh."
            )
        elif include_doc_prefix:
            facts.append(f"[Tài liệu: {document_title}; đoạn: {item.chunk_id}]\n{item.content}")
        else:
            facts.append(item.content)
        filtered_sources.append(src)
    return facts, filtered_sources

ingestion_service = IngestionService()
