"""
Product Agent Package
=====================
Chịu trách nhiệm xử lý các tác vụ về sản phẩm & trang phục của Rentzy:
  - Tìm kiếm mẫu váy/đầm theo màu sắc, size, phong cách, dịp tiệc
  - Tư vấn trang phục qua hình ảnh (Gemini Multimodal Vision Stylist)
  - Báo giá thuê và tình trạng sản phẩm cụ thể
"""

from app.agents.product.state import ProductAgentState
from app.agents.product.prompts import (
    HOTLINE_NUMBER,
    SHOWROOM_ADDRESS,
    COLLECTIONS_URL,
    LIQUIDATION_URL,
    PRODUCT_SUB_INTENTS,
    PRODUCT_FALLBACK_REPLY,
    build_product_prompt,
)
from app.agents.product.nodes import (
    analyze_product_query_node,
    retrieve_product_knowledge_node,
    generate_product_response_node,
)
from app.agents.product.constraints import parse_user_constraints
from app.agents.product.vision import ProductVisionAnalyzer, product_vision_analyzer, CatalogVisionAnalyzer, catalog_vision_analyzer
from app.agents.product.graph import product_graph, run

__all__ = [
    "ProductAgentState",
    "HOTLINE_NUMBER",
    "SHOWROOM_ADDRESS",
    "COLLECTIONS_URL",
    "LIQUIDATION_URL",
    "PRODUCT_SUB_INTENTS",
    "PRODUCT_FALLBACK_REPLY",
    "build_product_prompt",
    "analyze_product_query_node",
    "retrieve_product_knowledge_node",
    "generate_product_response_node",
    "parse_user_constraints",
    "ProductVisionAnalyzer",
    "product_vision_analyzer",
    "CatalogVisionAnalyzer",
    "catalog_vision_analyzer",
    "product_graph",
    "run",
]
