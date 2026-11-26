from qdrant_client import QdrantClient
from qdrant_client.http import models
from app.services.embedder import embedding_service
from app.db.qdrant import get_qdrant_client
from app.schemas.knowledge import SearchFilter, SearchRequest, SearchResponse, SearchResultItem, ChunkMetadata
from app.core.config import settings
from typing import List, Optional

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

        # 3. Thực hiện Vector Search bằng query_points
        search_response = self.client.query_points(
            collection_name=settings.QDRANT_COLLECTION_NAME,
            query=query_vector,
            query_filter=qdrant_filter,
            limit=search_req.top_k
        )
        search_results = search_response.points

        # 4. Chuẩn hóa kết quả trả về
        results_items = [self._point_to_item(res) for res in search_results]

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
        return sorted(
            (self._point_to_item(point) for point in points),
            key=lambda item: (item.metadata.chunk_index, item.chunk_id),
        )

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
