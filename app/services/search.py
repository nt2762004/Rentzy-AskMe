import logging
from qdrant_client import QdrantClient
from qdrant_client.http import models
from app.services.embedder import embedding_service
from app.db.qdrant import get_qdrant_client
from app.schemas.knowledge import SearchFilter, SearchRequest, SearchResponse, SearchResultItem, ChunkMetadata
from app.core.config import settings
from typing import List, Optional, Sequence

logger = logging.getLogger(__name__)

class KnowledgeSearchService:
    def __init__(self, qdrant_client: Optional[QdrantClient] = None):
        self._client = qdrant_client

    @property
    def client(self) -> QdrantClient:
        if self._client is None:
            self._client = get_qdrant_client()
        return self._client

    def search_knowledge(self, search_req: SearchRequest) -> SearchResponse:
        """
        Tìm kiếm ngữ nghĩa trên Qdrant Cloud 
        kết hợp bộ lọc Đa Metadata (status, topic, approver, version, source_url).
        """
        # 1. Tạo Query Embedding
        query_vector = embedding_service.generate_embedding(search_req.query)

        # 2. Dựng bộ lọc Multi-Metadata Qdrant Filter
        must_conditions = []
        filter_opts = search_req.filter or SearchFilter()

        if filter_opts:
            if filter_opts.status:
                must_conditions.append(models.FieldCondition(
                    key="status",
                    match=models.MatchValue(value=filter_opts.status)
                ))
            if filter_opts.record_id:
                must_conditions.append(models.FieldCondition(
                    key="record_id",
                    match=models.MatchValue(value=filter_opts.record_id)
                ))
            if filter_opts.topic:
                must_conditions.append(models.FieldCondition(
                    key="topic",
                    match=models.MatchValue(value=filter_opts.topic)
                ))
            if filter_opts.sub_topic:
                must_conditions.append(models.FieldCondition(
                    key="sub_topic",
                    match=models.MatchValue(value=filter_opts.sub_topic)
                ))
            if filter_opts.approver:
                must_conditions.append(models.FieldCondition(
                    key="approver",
                    match=models.MatchValue(value=filter_opts.approver)
                ))
            if filter_opts.version:
                must_conditions.append(models.FieldCondition(
                    key="version",
                    match=models.MatchValue(value=filter_opts.version)
                ))
            if filter_opts.content_type:
                must_conditions.append(models.FieldCondition(
                    key="content_type",
                    match=models.MatchValue(value=filter_opts.content_type)
                ))
            if filter_opts.document_id:
                must_conditions.append(models.FieldCondition(
                    key="document_id",
                    match=models.MatchValue(value=filter_opts.document_id)
                ))
            if filter_opts.source_url:
                must_conditions.append(models.FieldCondition(
                    key="source_url",
                    match=models.MatchValue(value=filter_opts.source_url)
                ))

        qdrant_filter = models.Filter(must=must_conditions) if must_conditions else None
        expected_status = filter_opts.status if filter_opts else None
        query_limit = (
            min(max(search_req.top_k * 3, search_req.top_k + 15), 50)
            if expected_status
            else search_req.top_k
        )

        # 3. Thực hiện Vector Search bằng query_points
        search_response = self.client.query_points(
            collection_name=settings.QDRANT_COLLECTION_NAME,
            query=query_vector,
            query_filter=qdrant_filter,
            limit=query_limit,
        )
        search_results = search_response.points

        # 4. Chuẩn hóa kết quả trả về và đối chiếu lại trạng thái thật từ PostgreSQL
        results_items = [self._point_to_item(res) for res in search_results]
        if expected_status:
            results_items = self._filter_items_by_db_status(results_items, expected_status=expected_status)
        results_items = results_items[:search_req.top_k]

        return SearchResponse(
            query=search_req.query,
            total_results=len(results_items),
            results=results_items
        )

    def get_document_chunks(self, document_id: str, *, max_chunks: int = 50) -> List[SearchResultItem]:
        """Read an active document in source order, without another embedding call."""
        if not document_id or max_chunks < 1:
            return []
        point_filter = models.Filter(must=[
            models.FieldCondition(key="status", match=models.MatchValue(value="active")),
            models.FieldCondition(key="document_id", match=models.MatchValue(value=document_id)),
        ])
        points = []
        offset = None
        while len(points) < max_chunks:
            page, offset = self.client.scroll(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                scroll_filter=point_filter,
                offset=offset,
                limit=min(50, max_chunks - len(points)),
                with_payload=True,
                with_vectors=False,
            )
            points.extend(page)
            if offset is None:
                break
        if offset is not None:
            raise ValueError("Knowledge document exceeds the bounded retrieval limit")
        items = sorted(
            (self._point_to_item(point) for point in points),
            key=lambda item: (item.metadata.chunk_index, item.chunk_id),
        )
        return self._filter_items_by_db_status(items, expected_status="active")

    @staticmethod
    def _filter_items_by_db_status(
        items: Sequence[SearchResultItem],
        *,
        expected_status: str,
    ) -> List[SearchResultItem]:
        """Enforce PostgreSQL document status so stale/orphan Qdrant points cannot leak."""
        if not items:
            return []
        doc_ids = list(dict.fromkeys(
            item.metadata.document_id
            for item in items
            if item.metadata and item.metadata.document_id
        ))
        try:
            from app.db.postgres import SessionLocal
            from app.services.ingestion import is_document_allowed_by_db, load_document_status_map

            db = SessionLocal()
            try:
                status_by_id, has_any_docs = load_document_status_map(db, doc_ids)
            finally:
                db.close()
        except Exception as exc:
            logger.warning("[KnowledgeSearch:DbStatusFilterSkipped] error=%s", type(exc).__name__)
            return list(items)

        return [
            item
            for item in items
            if is_document_allowed_by_db(
                item.metadata.document_id if item.metadata else "",
                status_by_id,
                has_any_docs,
                expected_status=expected_status,
            )
        ]

    @staticmethod
    def _point_to_item(res) -> SearchResultItem:
        payload = res.payload or {}
        meta = ChunkMetadata(
                document_id=payload.get("document_id", ""),
                document_title=payload.get("document_title"),
                chunk_id=payload.get("chunk_id"),
                chunk_index=payload.get("chunk_index", 0),
                total_chunks=payload.get("total_chunks"),
                prev_chunk_id=payload.get("prev_chunk_id"),
                next_chunk_id=payload.get("next_chunk_id"),
                section_title=payload.get("section_title"),
                parent_section=payload.get("parent_section"),
                heading_level=payload.get("heading_level"),
                breadcrumb=payload.get("breadcrumb"),
                content_type=payload.get("content_type", "policy_rule"),
                key_terms=payload.get("key_terms"),
                record_id=payload.get("record_id"),
                sub_topic=payload.get("sub_topic"),
                target_audience=payload.get("target_audience"),
                question=payload.get("question"),
                answer=payload.get("answer"),
                status=payload.get("status", "active"),
                topic=payload.get("topic", ""),
                source_url=payload.get("source_url", ""),
                effective_date=payload.get("effective_date"),
                updated_at=payload.get("updated_at", ""),
                approver=payload.get("approver", ""),
                version=payload.get("version", "1.0"),
        )
        return SearchResultItem(
            chunk_id=str(res.id),
            question=payload.get("question"),
            answer=payload.get("answer"),
            content=payload.get("content", ""),
            score=round(float(getattr(res, "score", 0) or 0), 4),
            metadata=meta
        )

search_service = KnowledgeSearchService()
