"""
Visual Product Search Service for Rentzy.
Thực hiện tìm kiếm trang phục tương đồng theo hình ảnh kết hợp lọc ràng buộc kinh doanh (giá, size, màu, danh mục).
Áp dụng Product-Level Deduplication và Multimodal LLM Reranker để mang lại kết quả chính xác nhất.
"""

import time
import logging
from typing import Any, Dict, List, Optional
from qdrant_client import QdrantClient
from qdrant_client.http import models

from app.core.config import settings
from app.db.qdrant import get_qdrant_client
from app.services.embedder import embedding_service
from app.services.reranker import visual_product_reranker

logger = logging.getLogger(__name__)


class VisualProductSearchService:
    def __init__(self, qdrant_client: Optional[QdrantClient] = None):
        self._client = qdrant_client

    @property
    def client(self) -> QdrantClient:
        if self._client is None:
            self._client = get_qdrant_client()
        return self._client

    def search_by_image(
        self,
        image_bytes: bytes,
        top_k: int = 4,
        user_message: Optional[str] = None,
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
        size: Optional[str] = None,
        category: Optional[str] = None,
        color: Optional[str] = None,
        enable_rerank: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Tìm kiếm sản phẩm thị giác từ bytes ảnh:
        1. Sinh vector 3072 chiều từ ảnh tải lên qua gemini-embedding-2.
        2. Tìm kiếm trong Qdrant collection 'rentzy_product_images' (Stage 1).
        3. Khử trùng lặp cấp sản phẩm và áp dụng bộ lọc nghiệp vụ.
        4. Rerank đa phương thức bằng Gemini Flash (Stage 2).
        """
        t0 = time.perf_counter()
        query_vector = embedding_service.generate_image_embedding(image_bytes)
        t_embed = (time.perf_counter() - t0) * 1000

        logger.info(
            "  ├── [VisualSearch:Embedding] Sinh vector ảnh 3072 dims thành công trong %.1fms",
            t_embed,
        )

        # Stage 1: Coarse retrieval từ Qdrant
        candidates = self.search_by_vector(
            query_vector=query_vector,
            top_k=max(top_k * 2, 8),
            min_price=min_price,
            max_price=max_price,
            size=size,
            category=category,
            color=color,
        )

        if not candidates:
            logger.info("  └── [VisualSearch:Done] Không có sản phẩm nào thỏa mãn điều kiện lọc")
            return []

        # Stage 2: Multimodal Reranking nếu được kích hoạt
        if enable_rerank and len(candidates) > 1:
            final_results = visual_product_reranker.rerank_products(
                image_bytes=image_bytes,
                candidates=candidates,
                user_message=user_message,
                top_k=top_k,
            )
        else:
            final_results = candidates[:top_k]

        return final_results

    def search_by_vector(
        self,
        query_vector: List[float],
        top_k: int = 4,
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
        size: Optional[str] = None,
        category: Optional[str] = None,
        color: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Tìm kiếm sản phẩm từ vector nhúng có sẵn trong Qdrant.
        """
        collection_name = settings.QDRANT_PRODUCT_COLLECTION_NAME

        # 1. Xây dựng bộ lọc Qdrant
        must_conditions: List[models.Condition] = [
            models.FieldCondition(
                key="status",
                match=models.MatchValue(value="active"),
            )
        ]

        if category:
            must_conditions.append(
                models.FieldCondition(
                    key="category",
                    match=models.MatchValue(value=category),
                )
            )

        if color:
            must_conditions.append(
                models.FieldCondition(
                    key="color",
                    match=models.MatchValue(value=color.lower()),
                )
            )

        if (min_price is not None and min_price > 0) or (max_price is not None and max_price > 0):
            price_kwargs = {}
            if min_price is not None and min_price > 0:
                price_kwargs["gte"] = float(min_price)
            if max_price is not None and max_price > 0:
                price_kwargs["lte"] = float(max_price)
            must_conditions.append(
                models.FieldCondition(
                    key="rental_price",
                    range=models.Range(**price_kwargs),
                )
            )

        if size:
            must_conditions.append(
                models.FieldCondition(
                    key="available_sizes",
                    match=models.MatchValue(value=size.upper()),
                )
            )

        qdrant_filter = models.Filter(must=must_conditions)

        # 2. Truy vấn Qdrant với limit rộng hơn để khử trùng lặp
        fetch_limit = max(top_k * 3, 12)
        try:
            t0 = time.perf_counter()
            search_response = self.client.query_points(
                collection_name=collection_name,
                query=query_vector,
                query_filter=qdrant_filter,
                limit=fetch_limit,
            )
            qdrant_ms = (time.perf_counter() - t0) * 1000
            raw_points = search_response.points
        except Exception as exc:
            logger.error("  └── [VisualSearch:Error] Truy vấn Qdrant thất bại: %s", exc)
            return []

        logger.info(
            "  ├── [VisualSearch:Qdrant] Truy vấn Qdrant (%.1fms) thu được %d điểm ứng viên thô:",
            qdrant_ms,
            len(raw_points),
        )

        # 3. Product-Level Deduplication (Khử trùng lặp theo product_id)
        seen_products: Dict[str, Dict[str, Any]] = {}
        for pt in raw_points:
            payload = pt.payload or {}
            pid = payload.get("product_id")
            score = round(float(pt.score), 4)

            if not pid:
                continue

            # Nếu sản phẩm đã thấy, chỉ giữ lại ảnh có điểm similarity cao nhất
            if pid in seen_products:
                if score > seen_products[pid]["similarity_score"]:
                    seen_products[pid]["similarity_score"] = score
                continue

            seen_products[pid] = {
                "product_id": pid,
                "name": payload.get("name", ""),
                "category": payload.get("category", ""),
                "color": payload.get("color"),
                "rental_price": payload.get("rental_price", 0),
                "brand_price": payload.get("brand_price"),
                "available_sizes": payload.get("available_sizes") or [],
                "primary_image_url": payload.get("primary_image_url"),
                "product_detail_url": payload.get("product_detail_url"),
                "status": payload.get("status", "active"),
                "description": payload.get("description", ""),
                "similarity_score": score,
            }

        # Sắp xếp theo độ tương đồng giảm dần
        deduplicated_results = sorted(
            seen_products.values(),
            key=lambda x: x["similarity_score"],
            reverse=True,
        )

        for idx, p in enumerate(deduplicated_results[:6], 1):
            sizes_str = ", ".join(p.get("available_sizes") or []) or "F"
            logger.info(
                "  │     • #%d [%s] %s | Cosine: %.4f | Giá: %sđ | Size: %s",
                idx,
                p["product_id"],
                p["name"],
                p["similarity_score"],
                f"{p['rental_price']:,}",
                sizes_str,
            )

        logger.info(
            "  ├── [VisualSearch:Deduplicate] Khử trùng lặp cấp sản phẩm -> %d sản phẩm duy nhất",
            len(deduplicated_results),
        )

        return deduplicated_results[:top_k]


visual_product_search_service = VisualProductSearchService()
