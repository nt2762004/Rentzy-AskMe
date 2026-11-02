"""
Rentzy Catalog Grounding Service.
Truy vấn trực tiếp kho sản phẩm và danh mục thời trang của Rentzy qua Public Consumer API (https://api.rentzy.vn).
Đảm bảo định vị thương hiệu và mẫu thiết kế chuẩn xác 100% theo hệ thống của Rentzy (Rentzy-Centric Grounding).
"""

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple
import httpx

from app.services.rentzy_brands import rentzy_brand_service, normalize_brand_key
from app.services.reranker import visual_product_reranker

logger = logging.getLogger(__name__)

# Bảng quy đổi thuộc tính thời trang sang từ khóa tìm kiếm Rentzy
COLOR_MAP = {
    "nau": "nâu", "brown": "nâu", "chocolate": "nâu", "mocha": "nâu",
    "trang": "trắng", "white": "trắng", "ivory": "trắng",
    "den": "đen", "black": "đen",
    "do": "đỏ", "red": "đỏ", "burgundy": "đỏ",
    "xanh": "xanh", "blue": "xanh", "green": "xanh", "navy": "xanh",
    "vang": "vàng", "yellow": "vàng", "gold": "vàng",
    "hong": "hồng", "pink": "hồng", "rose": "hồng",
    "tim": "tím", "purple": "tím", "lilac": "tím",
    "cam": "cam", "orange": "cam",
    "be": "be", "beige": "be",
    "kem": "kem", "cream": "kem",
    "bac": "bạc", "silver": "bạc",
}

MATERIAL_KEYWORDS = [
    ("lua to", "lụa tơ"),
    ("lua", "lụa tơ"),
    ("silk", "lụa tơ"),
    ("satin", "satin"),
    ("voan", "voan"),
    ("chiffon", "chiffon"),
    ("ren", "ren"),
    ("lace", "ren"),
    ("tafta", "tafta"),
    ("taffeta", "tafta"),
    ("tweed", "tweed"),
    ("nhung", "nhung"),
    ("velvet", "nhung"),
]

DETAIL_KEYWORDS = [
    ("dinh hoa", "đính hoa"),
    ("hoa vai", "đính hoa"),
    ("hoa cai", "đính hoa"),
    ("hoa", "đính hoa"),
    ("rosette", "đính hoa"),
    ("flower", "đính hoa"),
    ("co yem", "cổ yếm"),
    ("yem", "cổ yếm"),
    ("halter", "cổ yếm"),
    ("xep tang", "xếp tầng"),
    ("tang", "xếp tầng"),
    ("tier", "xếp tầng"),
    ("ho lung", "hở lưng"),
    ("backless", "hở lưng"),
    ("xe ta", "xẻ tà"),
    ("slit", "xẻ tà"),
    ("cup nguc", "cúp ngực"),
    ("cup", "cúp ngực"),
    ("strapless", "cúp ngực"),
    ("corset", "corset"),
    ("tay bong", "tay bồng"),
    ("puff", "tay bồng"),
    ("tre vai", "trễ vai"),
    ("off shoulder", "trễ vai"),
    ("2 day", "2 dây"),
    ("hai day", "2 dây"),
    ("camisole", "2 dây"),
]


def extract_distinctive_model_tokens(model_name: str, brand: Optional[str] = None) -> List[str]:
    """
    Bóc tách các token danh từ riêng / định danh thiết kế cốt lõi từ tên mẫu sản phẩm.
    Loại bỏ các danh từ thời trang phổ thông (dress, set, corset, mini, midi, maxi, màu sắc, từ tiếp thị).
    """
    if not model_name:
        return []

    clean = model_name
    if brand:
        clean = re.sub(re.escape(brand), "", clean, flags=re.IGNORECASE)

    words_orig = clean.split()
    tokens: List[str] = []

    # Tập hợp các danh từ và tính từ thời trang phổ biến cần lọc bỏ khi lấy token định danh riêng
    GENERIC_FASHION_TOKENS = {
        "dress", "dresses", "set", "sets", "gown", "gowns", "corset", "skirt", "skirts",
        "cloak", "cape", "midi", "maxi", "mini", "suit", "blazer", "slip", "drape", "draped",
        "pleated", "ruched", "bubble", "peplum", "smocked", "babydoll", "bodycon", "cutout",
        "halter", "tube", "strapless", "backless", "offshoulder", "shoulder", "sleeveless",
        "dam", "vay", "ao", "quan", "chan", "dai", "ngan", "cup", "nguc", "xe", "ta", "yem",
        "croptop", "top", "khoac", "nu", "nam", "women", "womens", "lady", "girl", "unisex",
        # Màu sắc & chất liệu phổ thông
        "trang", "den", "do", "xanh", "vang", "tim", "hong", "nau", "cam", "be", "kem", "bac",
        "white", "black", "red", "blue", "yellow", "purple", "pink", "brown", "orange", "cream", "gold", "silver",
        "lua", "to", "voan", "ren", "tafta", "tweed", "nhung", "cotton", "chiffon", "satin", "silk",
        # Từ đệm
        "and", "with", "the", "for", "by", "of", "in", "a", "an", "phoi", "dinh", "kem", "hoa",
    }

    for w in words_orig:
        w_clean = re.sub(r"^[^\w]+|[^\w]+$", "", w)
        w_norm = normalize_brand_key(w_clean)
        if len(w_norm) >= 4 and w_norm not in GENERIC_FASHION_TOKENS:
            tokens.append(w_clean)

    return tokens


class RentzyCatalogService:
    """Service tra cứu và đối chiếu sản phẩm thời trang trực tiếp trên kho Rentzy."""

    def __init__(self, base_url: str = "https://api.rentzy.vn", timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._search_url = f"{self.base_url}/v1/consumer/product/list"
        self._detail_url = f"{self.base_url}/v1/product/product-detail"

    def get_product_by_id(self, product_id: int) -> Optional[Dict[str, Any]]:
        """Truy vấn thông tin chi tiết một sản phẩm theo ID từ Rentzy API."""
        try:
            url = f"{self.base_url}/v1/product/{product_id}"
            with httpx.Client(timeout=self.timeout) as client:
                res = client.get(url)
                if res.status_code != 200:
                    return None
                it = res.json()
                if not it or not isinstance(it, dict) or "id" not in it:
                    return None

                bid = it.get("brandId")
                brand_info = rentzy_brand_service.get_brand_by_id(bid) if bid else None
                brand_name = brand_info.get("name") if brand_info else f"Brand #{bid}" if bid else "Thương hiệu đối tác Rentzy"

                img_path = it.get("primaryImageUrl") or ""
                full_img = f"https://img.rentzy.vn{img_path}" if img_path.startswith("/") else img_path

                return {
                    "product_id": it.get("id"),
                    "name": it.get("name"),
                    "product_code": it.get("productCode"),
                    "brand_id": bid,
                    "brand_name": brand_name,
                    "brand": brand_name,
                    "category_id": it.get("categoryId"),
                    "category": it.get("categoryName") or "Đầm",
                    "description": it.get("description", "") or "",
                    "primary_image_url": full_img,
                    "detail_url": f"https://rentzy.vn/product/{it.get('id')}",
                    "rental_price": it.get("rentalPrice"),
                    "sale_price": it.get("salePrice"),
                    "original_price": it.get("originalPrice"),
                }
        except Exception as exc:
            logger.warning("[RentzyCatalog:Error] Lỗi khi tra cứu product ID %s: %s", product_id, exc)
            return None

    def search_products(self, query: str, page: int = 1, page_size: int = 10, max_pages: int = 2) -> List[Dict[str, Any]]:
        """Truy vấn danh sách sản phẩm từ Rentzy Consumer API theo từ khóa tìm kiếm (hỗ trợ pagination lồng nhau)."""
        clean_query = query.strip()
        if not clean_query:
            return []

        all_results: List[Dict[str, Any]] = []
        seen_pids = set()

        try:
            with httpx.Client(timeout=self.timeout) as client:
                current_page = page
                while current_page <= max_pages:
                    payload = {
                        "search": clean_query,
                        "pagination": {
                            "page": current_page,
                            "pageSize": page_size,
                        },
                    }
                    res = client.post(self._search_url, json=payload)
                    if res.status_code != 200:
                        logger.warning("[RentzyCatalog] Query '%s' (Page %d) HTTP %d: %s", clean_query, current_page, res.status_code, res.text[:100])
                        break

                    data = res.json()
                    raw_items = data.get("items", []) or []
                    if not raw_items:
                        break

                    for it in raw_items:
                        pid = it.get("id")
                        if not pid or pid in seen_pids:
                            continue
                        seen_pids.add(pid)
                        bid = it.get("brandId")
                        brand_info = rentzy_brand_service.get_brand_by_id(bid) if bid else None
                        brand_name = brand_info.get("name") if brand_info else f"Brand #{bid}" if bid else "Thương hiệu đối tác Rentzy"

                        img_path = it.get("primaryImageUrl") or ""
                        full_img = f"https://img.rentzy.vn{img_path}" if img_path.startswith("/") else img_path

                        all_results.append({
                            "product_id": pid,
                            "name": it.get("name"),
                            "product_code": it.get("productCode"),
                            "brand_id": bid,
                            "brand_name": brand_name,
                            "category_id": it.get("categoryId"),
                            "category": it.get("categoryName") or "Đầm",
                            "color": clean_query,
                            "description": it.get("description", "") or "",
                            "primary_image_url": full_img,
                            "detail_url": f"https://rentzy.vn/product/{pid}",
                            "rental_price": it.get("rentalPrice"),
                            "sale_price": it.get("salePrice"),
                            "original_price": it.get("originalPrice"),
                        })

                    total = data.get("total", 0)
                    if len(seen_pids) >= total or len(raw_items) < page_size:
                        break

                    current_page += 1

            return all_results

        except Exception as exc:
            logger.warning("[RentzyCatalog:Error] Lỗi khi gọi search Rentzy cho '%s': %s", clean_query, exc)
            return all_results

    def extract_fashion_attributes(self, text: str) -> Dict[str, List[str]]:
        """Bóc tách màu sắc, chất liệu và chi tiết trang phục từ chuỗi mô tả thị giác."""
        norm = normalize_brand_key(text)

        colors: List[str] = []
        for k, v in COLOR_MAP.items():
            if k == "cam" and any(w in norm for w in ["goi cam", "cam giac", "cam hung", "tinh cam"]):
                continue
            if re.search(rf"\b{k}\b", norm):
                if v not in colors:
                    colors.append(v)

        materials: List[str] = []
        for pat, mat_vn in MATERIAL_KEYWORDS:
            if pat in norm:
                if mat_vn not in materials:
                    materials.append(mat_vn)

        details: List[str] = []
        for pat, det_vn in DETAIL_KEYWORDS:
            if pat in norm:
                if det_vn not in details:
                    details.append(det_vn)

        return {"colors": colors, "materials": materials, "details": details}

    def generate_search_queries(self, analysis_data: Dict[str, Any]) -> List[str]:
        """
        Sinh ra danh sách các truy vấn tìm kiếm tiếng Việt mục tiêu cho Rentzy Catalog:
        - Nếu có thương hiệu xác định (brand_or_designer): Ưu tiên tuyệt đối tìm kiếm theo tên Thương hiệu và Model/Mã.
        - Kháng lỗi chính tả & Mở rộng Token (Typo Tolerance): Trích xuất các danh từ riêng độc lập từ tên mẫu để tìm kiếm phân cấp.
        - Nếu không có thương hiệu: Kết hợp Token tên mẫu (nếu có) và tổ hợp thuộc tính thời trang (chất liệu, màu sắc, chi tiết).
        """
        raw_brand = str(analysis_data.get("brand_or_designer") or "").strip()
        generic_markers = ["chưa", "may đo", "unknown", "không rõ", "tự thiết kế"]
        is_known_brand = bool(raw_brand) and not any(g in raw_brand.lower() for g in generic_markers)

        model_name = str(analysis_data.get("model_name") or "").strip()
        category = str(analysis_data.get("category") or "").strip()
        distinctive_tokens = extract_distinctive_model_tokens(model_name, brand=raw_brand if is_known_brand else None)

        queries: List[str] = []

        if is_known_brand:
            # 1. Truy vấn tên thương hiệu trực tiếp (VD: "XCESSMODE", "22GRAM CLUB", "Huong Boutique")
            queries.append(raw_brand)

            # Nếu là thương hiệu đối tác Rentzy, thêm cả canonical brand name
            canonical = rentzy_brand_service.get_canonical_brand_name(raw_brand)
            if canonical and canonical.lower() != raw_brand.lower():
                queries.append(canonical)

            # 2. Truy vấn Tên mẫu thiết kế nguyên vẹn nếu có
            if model_name and not any(g in model_name.lower() for g in generic_markers):
                clean_model = model_name
                if raw_brand.lower() in clean_model.lower():
                    clean_model = re.sub(re.escape(raw_brand), "", clean_model, flags=re.IGNORECASE).strip()
                if clean_model and len(clean_model) >= 3:
                    queries.append(f"{raw_brand} {clean_model}")
                    queries.append(clean_model)

                    # Bổ sung: Trích xuất các cụm 2 từ và 3 từ đầu của tên mẫu thiết kế (Proper Noun N-grams)
                    # Ví dụ: "La Tierra Misma Draped Mini Dress" -> "La Tierra", "La Tierra Misma"
                    m_words = [w for w in re.sub(r"[^\w\s]", " ", clean_model).split() if len(w) >= 2]
                    if len(m_words) >= 2 and m_words[0].lower() not in ["dress", "skirt", "corset", "dam", "vay"]:
                        queries.append(f"{m_words[0]} {m_words[1]}")
                    if len(m_words) >= 3 and m_words[0].lower() not in ["dress", "skirt", "corset", "dam", "vay"]:
                        queries.append(f"{m_words[0]} {m_words[1]} {m_words[2]}")

            # 3. Phân cấp Token định danh riêng biệt (Proper Noun Tokenization) để kháng lỗi chính tả kho hàng
            for tok in distinctive_tokens:
                queries.append(tok)
                queries.append(f"{raw_brand} {tok}")

            # 4. Truy vấn Tên thương hiệu + Phân loại (VD: "XCESSMODE áo", "XCESSMODE chân váy")
            if category and not any(w in category.lower() for w in ["trang phục", "đồ"]):
                queries.append(f"{raw_brand} {category}")

            # 5. Các từ khóa tìm kiếm tiếng Việt cụ thể từ Gemini Vision nếu có nhắc đến thương hiệu hoặc tên BST
            for k in analysis_data.get("search_keywords", []):
                if isinstance(k, str) and (raw_brand.lower() in k.lower() or len(k.split()) >= 3):
                    queries.append(k)
        else:
            # Trường hợp đồ vô danh/chưa rõ thương hiệu:
            # Nếu có token định danh từ tên mẫu, ưu tiên tìm trước để đối chiếu sản phẩm gốc
            for tok in distinctive_tokens:
                queries.append(tok)
            if model_name and not any(g in model_name.lower() for g in generic_markers) and len(model_name.split()) <= 4:
                queries.append(model_name)

            # Sinh truy vấn theo thuộc tính thị giác
            combined_text = " ".join([
                category,
                str(analysis_data.get("main_color") or ""),
                str(analysis_data.get("material") or ""),
                " ".join(analysis_data.get("standout_details") or []) if isinstance(analysis_data.get("standout_details"), list) else str(analysis_data.get("standout_details") or ""),
                model_name,
                " ".join(analysis_data.get("search_keywords") or []) if isinstance(analysis_data.get("search_keywords"), list) else str(analysis_data.get("search_keywords") or ""),
            ])

            extracted = self.extract_fashion_attributes(combined_text)
            colors = extracted["colors"]
            materials = extracted["materials"]
            details = extracted["details"]

            # 1. Kết hợp Màu + Chi tiết nổi bật (VD: "nâu đính hoa", "trắng cúp ngực")
            for c in colors:
                for d in details:
                    queries.append(f"{c} {d}")

            # 2. Kết hợp Chất liệu + Màu (VD: "lụa tơ nâu", "đầm lụa tơ nâu")
            for m in materials:
                for c in colors:
                    queries.append(f"{m} {c}")
                    queries.append(f"đầm {m} {c}")

            # 3. Kết hợp Chi tiết + Chi tiết (VD: "cổ yếm đính hoa")
            if len(details) >= 2:
                queries.append(f"{details[0]} {details[1]}")

            # 4. Các từ khóa tìm kiếm tiếng Việt có sẵn từ Gemini Vision
            for k in analysis_data.get("search_keywords", []):
                if isinstance(k, str) and any(ord(char) > 127 for char in k):
                    queries.append(k)

            # 5. Phân loại + Màu (VD: "đầm nâu")
            for c in colors:
                queries.append(f"đầm {c}")

        # Khử trùng lặp và giữ thứ tự ưu tiên
        seen: Set[str] = set()
        deduped: List[str] = []
        for q in queries:
            q_clean = " ".join(q.split())
            if q_clean and q_clean.lower() not in seen:
                seen.add(q_clean.lower())
                deduped.append(q_clean)

        return deduped[:12]

    def ground_product(
        self,
        analysis_data: Dict[str, Any],
        image_bytes: Optional[bytes] = None,
        user_message: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Đối chiếu đặc trưng thị giác với kho Rentzy và trả về sản phẩm chính thức nếu tìm thấy.
        Sử dụng cơ chế 2 giai đoạn:
        - Giai đoạn 1: Thu thập ứng viên đa truy vấn từ Rentzy Consumer API kèm Brand Protection Guardrail.
        - Giai đoạn 2: Rerank và chấm điểm tương đồng đa phương thức bằng Gemini Flash.
        """
        raw_brand = str(analysis_data.get("brand_or_designer") or "").strip()
        generic_markers = ["chưa", "may đo", "unknown", "không rõ", "tự thiết kế"]
        is_known_brand = bool(raw_brand) and not any(g in raw_brand.lower() for g in generic_markers)

        model_name = str(analysis_data.get("model_name") or "").strip()
        clean_model = model_name
        if clean_model:
            for g in generic_markers:
                clean_model = re.sub(re.escape(g), "", clean_model, flags=re.IGNORECASE).strip()
            if is_known_brand:
                clean_model = re.sub(re.escape(raw_brand), "", clean_model, flags=re.IGNORECASE).strip()

        distinctive_tokens = extract_distinctive_model_tokens(model_name, brand=raw_brand)
        distinctive_token_set = {tok.lower() for tok in distinctive_tokens}

        queries = self.generate_search_queries(analysis_data)
        if not queries:
            return None

        logger.info("  ├── [RentzyGrounding:Start] Bắt đầu tra cứu kho Rentzy với %d queries: %s (Brand: '%s')", len(queries), queries[:4], raw_brand or "Không rõ")

        candidates: Dict[int, Dict[str, Any]] = {}
        for q in queries:
            is_model_specific_query = (
                q.lower() in distinctive_token_set
                or (clean_model and len(clean_model) >= 3 and clean_model.lower() in q.lower())
            )
            items = self.search_products(q, page=1, page_size=10)
            for it in items:
                # Brand Protection Guardrail:
                # Nếu thương hiệu được phân tích là xác định, loại bỏ các sản phẩm từ thương hiệu khác
                # TRỪ KHI sản phẩm được tìm thấy thông qua truy vấn tên mẫu định danh độc nhất (Model-specific query).
                # Với truy vấn tên mẫu độc nhất, sản phẩm được phép lọt vào vòng Multimodal Reranking để Gemini
                # đối chiếu hình ảnh thị giác trực tiếp (corset, xẻ tà, boning, họa tiết).
                if is_known_brand and not is_model_specific_query:
                    if not rentzy_brand_service.are_brands_compatible(raw_brand, it.get("brand_name")):
                        continue

                pid = it["product_id"]
                if pid not in candidates:
                    candidates[pid] = {
                        "item": it,
                        "matches": [q],
                        "rule_score": 0.0,
                        "has_model_match": is_model_specific_query,
                    }
                else:
                    candidates[pid]["matches"].append(q)
                    if is_model_specific_query:
                        candidates[pid]["has_model_match"] = True

        if not candidates:
            # Chỉ kích hoạt Phase 2 khi chưa rõ thương hiệu hoặc có định danh tên mẫu cụ thể
            if image_bytes and (not is_known_brand or (clean_model and len(clean_model) >= 3)):
                logger.info("  ├── [RentzyGrounding:Phase2] Vòng 1 không tìm thấy ứng viên -> Kích hoạt Phase 2 Visual Attribute Search...")
                fallback_res = self._fallback_visual_attribute_search(
                    analysis_data=analysis_data,
                    image_bytes=image_bytes,
                    user_message=user_message,
                    existing_candidates={},
                    previous_best_score=0.0,
                )
                if fallback_res:
                    return fallback_res
            logger.info("  └── [RentzyGrounding:Done] Không tìm thấy sản phẩm ứng viên nào tương thích trên kho Rentzy")
            return None

        # Chấm điểm đối chiếu theo thuộc tính (Rule-based scoring)
        color = str(analysis_data.get("main_color") or "").lower()
        mat = str(analysis_data.get("material") or "").lower()
        details_list = analysis_data.get("standout_details") or []
        details_str = (" ".join(details_list) if isinstance(details_list, list) else str(details_list)).lower()

        candidate_list: List[Dict[str, Any]] = []
        for pid, cand in candidates.items():
            it = cand["item"]
            full_text = f"{it.get('name', '')} {it.get('description', '')}".lower()
            score = 10.0 * len(cand["matches"])

            # Ưu tiên vượt trội cho ứng viên khớp từ truy vấn tên mẫu định danh độc nhất (+100.0)
            if cand.get("has_model_match"):
                score += 100.0

            # Bonus nếu thương hiệu trùng khớp
            if is_known_brand and rentzy_brand_service.are_brands_compatible(raw_brand, it.get("brand_name")):
                score += 50.0

            for c in ["nâu", "trắng", "đen", "đỏ", "xanh", "vàng", "hồng", "tím", "cam", "be", "kem"]:
                if c in color and c in full_text:
                    score += 35.0

            for m in ["lụa tơ", "lụa", "satin", "voan", "ren", "tafta", "tweed"]:
                if m in mat and m in full_text:
                    score += 25.0

            for d in ["đính hoa", "cổ yếm", "xếp tầng", "hở lưng", "xẻ tà", "cúp ngực", "corset"]:
                if d in details_str and d in full_text:
                    score += 30.0

            cand["rule_score"] = score
            it["similarity_score"] = score
            candidate_list.append(it)

        # Sắp xếp ứng viên theo điểm rule
        candidate_list = sorted(candidate_list, key=lambda x: x.get("similarity_score", 0.0), reverse=True)

        top_candidates = candidate_list[:6]

        # Trường hợp chỉ có đúng 1 ứng viên và không có ảnh để Rerank (Text-only grounding)
        if len(top_candidates) == 1 and not image_bytes:
            best_cand = candidates[top_candidates[0]["product_id"]]
            it = best_cand["item"]
            if is_known_brand and not rentzy_brand_service.are_brands_compatible(raw_brand, it.get("brand_name")):
                return None

            if best_cand["rule_score"] >= 60.0:
                logger.info(
                    "  ├── [RentzyGrounding:SingleCandidate] Khớp duy nhất 1 sản phẩm: [%s] %s | Brand: %s (Rule Score: %.1f)",
                    it["product_id"],
                    it["name"],
                    it["brand_name"],
                    best_cand["rule_score"],
                )
                return {
                    "product_id": it["product_id"],
                    "name": it["name"],
                    "brand": it["brand_name"],
                    "brand_id": it["brand_id"],
                    "primary_image_url": it["primary_image_url"],
                    "detail_url": it["detail_url"],
                    "rental_price": it.get("rental_price"),
                    "sale_price": it.get("sale_price"),
                    "confidence_score": round(best_cand["rule_score"] / 100.0, 2),
                    "matched_queries": best_cand["matches"],
                }

        # Giai đoạn 2: Multimodal Reranking bằng Gemini Flash nếu có image_bytes
        if image_bytes and len(top_candidates) >= 1:
            try:
                reranked = visual_product_reranker.rerank_products(
                    image_bytes=image_bytes,
                    candidates=top_candidates,
                    user_message=user_message,
                    top_k=3,
                )
                if reranked:
                    best = reranked[0]
                    raw_rerank = best.get("rerank_score")
                    score_val = float(raw_rerank) if raw_rerank is not None else 0.0

                    # Brand Protection Guardrail:
                    # Nếu thương hiệu khác nhau:
                    # - Nếu điểm rerank xuất sắc (>= 0.85): chứng minh đặc trưng giải phẫu trang phục hoàn toàn trùng khớp,
                    #   khôi phục và chuẩn hóa thương hiệu theo sản phẩm chính hãng trong kho Rentzy!
                    # - Nếu điểm rerank < 0.85: kích hoạt guardrail bảo vệ thương hiệu và từ chối.
                    is_brand_compat = rentzy_brand_service.are_brands_compatible(raw_brand, best.get("brand_name"))
                    if is_known_brand and not is_brand_compat:
                        if score_val < 0.85:
                            logger.warning(
                                "  ├── [RentzyGrounding:Rejected] Mẫu [%s] %s bị từ chối vì thương hiệu %s không khớp với %s (Điểm Rerank: %.2f < 0.85)",
                                best.get("product_id"),
                                best.get("name"),
                                best.get("brand_name"),
                                raw_brand,
                                score_val,
                            )
                            if image_bytes and (clean_model and len(clean_model) >= 3):
                                fallback_res = self._fallback_visual_attribute_search(
                                    analysis_data=analysis_data,
                                    image_bytes=image_bytes,
                                    user_message=user_message,
                                    existing_candidates=candidates,
                                    previous_best_score=score_val,
                                )
                                if fallback_res:
                                    return fallback_res
                            return None
                        else:
                            logger.info(
                                "  ├── [RentzyGrounding:BrandRecovered] Điểm rerank %.2f >= 0.85 xác nhận chuẩn xác mẫu thiết kế! Chuẩn hóa thương hiệu từ '%s' sang '%s'",
                                score_val,
                                raw_brand,
                                best.get("brand_name"),
                            )

                    logger.info(
                        "  ├── [RentzyGrounding:Reranked] Mẫu sản phẩm hàng đầu Rentzy: [%s] %s | Brand: %s | Điểm Rerank: %.2f",
                        best.get("product_id"),
                        best.get("name"),
                        best.get("brand_name"),
                        score_val,
                    )
                    min_score = 0.65 if (is_known_brand and is_brand_compat) else 0.80
                    is_confident = (score_val >= min_score if score_val <= 1.0 else score_val >= min_score * 100.0)

                    # Phase 2 Trigger: Nếu điểm Rerank vòng 1 < 0.85 và có tên mẫu cụ thể, thử mở rộng tìm kiếm theo thuộc tính thị giác
                    # để đảm bảo không bỏ sót sản phẩm chuẩn xác hơn từ thương hiệu thực sự
                    if image_bytes and score_val < 0.85 and (not is_known_brand or (clean_model and len(clean_model) >= 3)):
                        logger.info("  ├── [RentzyGrounding:Phase2] Điểm Rerank vòng 1 là %.2f < 0.85 -> Thử tìm kiếm mở rộng theo thuộc tính thị giác (Phase 2)...", score_val)
                        fallback_res = self._fallback_visual_attribute_search(
                            analysis_data=analysis_data,
                            image_bytes=image_bytes,
                            user_message=user_message,
                            existing_candidates=candidates,
                            previous_best_score=score_val,
                        )
                        if fallback_res:
                            return fallback_res

                    if is_confident:
                        return {
                            "product_id": best.get("product_id"),
                            "name": best.get("name"),
                            "brand": best.get("brand_name"),
                            "brand_id": best.get("brand_id"),
                            "primary_image_url": best.get("primary_image_url"),
                            "detail_url": best.get("detail_url"),
                            "rental_price": best.get("rental_price"),
                            "sale_price": best.get("sale_price"),
                            "confidence_score": score_val,
                            "matched_queries": candidates[best["product_id"]]["matches"],
                        }
                    else:
                        logger.info("  ├── [RentzyGrounding:LowScore] Điểm rerank %.2f chưa đạt ngưỡng tin cậy >= %.2f", score_val, min_score)
                        return None
            except Exception as e:
                logger.warning("[RentzyGrounding:Warning] Lỗi khi Rerank qua Gemini: %s", e)

        # Fallback dùng kết quả rule-based chỉ khi KHÔNG có image_bytes và điểm rule rất cao (>= 85.0)
        if not image_bytes and candidate_list:
            best_cand = candidates[candidate_list[0]["product_id"]]
            it = best_cand["item"]
            if is_known_brand and not rentzy_brand_service.are_brands_compatible(raw_brand, it.get("brand_name")):
                return None

            if best_cand["rule_score"] >= 85.0:
                logger.info(
                    "  └── [RentzyGrounding:Done] Chọn theo điểm rule: [%s] %s | Brand: %s (Score: %.1f)",
                    it["product_id"],
                    it["name"],
                    it["brand_name"],
                    best_cand["rule_score"],
                )
                return {
                    "product_id": it["product_id"],
                    "name": it["name"],
                    "brand": it["brand_name"],
                    "brand_id": it["brand_id"],
                    "primary_image_url": it["primary_image_url"],
                    "detail_url": it["detail_url"],
                    "rental_price": it.get("rental_price"),
                    "sale_price": it.get("sale_price"),
                    "confidence_score": best_cand["rule_score"],
                    "matched_queries": best_cand["matches"],
                }

        return None

    def _fallback_visual_attribute_search(
        self,
        analysis_data: Dict[str, Any],
        image_bytes: bytes,
        user_message: Optional[str] = None,
        existing_candidates: Optional[Dict[int, Any]] = None,
        previous_best_score: float = 0.0,
    ) -> Optional[Dict[str, Any]]:
        """
        Phase 2 Fallback: Mở rộng tìm kiếm theo các đặc trưng thị giác cốt lõi (Visual Attributes)
        trên toàn bộ kho Rentzy mà không bị ràng buộc bởi Brand Protection Guardrail.
        Chỉ chấp nhận sản phẩm nếu Gemini Multimodal Reranker chấm điểm xuất sắc (>= 0.85).
        """
        color = str(analysis_data.get("main_color") or "").lower()
        mat = str(analysis_data.get("material") or "").lower()
        details_list = analysis_data.get("standout_details") or []
        details_str = (" ".join(details_list) if isinstance(details_list, list) else str(details_list)).lower()
        keywords = analysis_data.get("search_keywords") or []

        # Sinh các truy vấn thị giác cốt lõi
        v_queries = []

        # 0. Ưu tiên cao nhất: Tên mẫu thiết kế hoặc các cụm từ định danh (Proper Noun N-grams)
        model_name = str(analysis_data.get("model_name") or "").strip()
        if model_name:
            m_words = [w for w in re.sub(r"[^\w\s]", " ", model_name).split() if len(w) >= 2]
            if len(m_words) >= 2 and m_words[0].lower() not in ["dress", "skirt", "corset", "dam", "vay"]:
                v_queries.append(f"{m_words[0]} {m_words[1]}")
            if len(m_words) >= 3 and m_words[0].lower() not in ["dress", "skirt", "corset", "dam", "vay"]:
                v_queries.append(f"{m_words[0]} {m_words[1]} {m_words[2]}")

        fashion_details = ["ngắn tà dài", "tà dài", "xẻ tà", "corset", "cúp ngực", "ren", "lụa", "cổ yếm", "đính hoa", "trễ vai", "hai dây", "xếp ly", "dạ hội"]
        matched_details = [d for d in fashion_details if d in details_str or d in mat]

        fashion_colors = ["kem", "trắng", "nâu", "đen", "đỏ", "xanh", "vàng", "hồng", "be", "tím", "cam"]
        matched_colors = [c for c in fashion_colors if c in color]

        # 1. Chi tiết + Màu (VD: "corset kem", "xẻ tà kem", "cúp ngực kem")
        for d in matched_details[:3]:
            for c in matched_colors[:2]:
                v_queries.append(f"{d} {c}")
                v_queries.append(f"đầm {d} {c}")
            v_queries.append(f"đầm {d}")
            v_queries.append(d)

        # 2. Chi tiết + Chi tiết (VD: "corset xẻ tà", "ren cúp ngực")
        if len(matched_details) >= 2:
            v_queries.append(f"{matched_details[0]} {matched_details[1]}")
            v_queries.append(f"đầm {matched_details[0]} {matched_details[1]}")

        # 3. Các search_keywords từ Gemini Vision (tiếng Việt)
        for k in keywords:
            if isinstance(k, str) and len(k.split()) >= 2 and any(ord(ch) > 127 for ch in k):
                v_queries.append(k)

        # Khử trùng lặp
        seen = set()
        deduped_v_queries = []
        for q in v_queries:
            qc = " ".join(q.split())
            if qc and qc.lower() not in seen:
                seen.add(qc.lower())
                deduped_v_queries.append(qc)

        if not deduped_v_queries:
            return None

        logger.info("  ├── [VisualFallback:Queries] Tìm kiếm thị giác mở rộng với %d queries: %s", len(deduped_v_queries), deduped_v_queries[:5])

        fb_candidates: Dict[int, Dict[str, Any]] = {}
        existing_pids = set(existing_candidates.keys()) if existing_candidates else set()

        for q in deduped_v_queries[:8]:
            items = self.search_products(q, page=1, page_size=8)
            for it in items:
                pid = it["product_id"]
                if pid in existing_pids:
                    continue
                if pid not in fb_candidates:
                    fb_candidates[pid] = {
                        "item": it,
                        "matches": [q],
                        "rule_score": 0.0,
                    }
                else:
                    fb_candidates[pid]["matches"].append(q)

        if not fb_candidates:
            return None

        # Chấm điểm rule cho ứng viên fallback
        fb_list = []
        for pid, cand in fb_candidates.items():
            it = cand["item"]
            full_text = f"{it.get('name', '')} {it.get('description', '')}".lower()
            score = 15.0 * len(cand["matches"])

            for c in matched_colors:
                if c in full_text:
                    score += 30.0
            for d in matched_details:
                if d in full_text:
                    score += 25.0

            cand["rule_score"] = score
            it["similarity_score"] = score
            fb_list.append(it)

        fb_list = sorted(fb_list, key=lambda x: x.get("similarity_score", 0.0), reverse=True)
        top_fb_candidates = fb_list[:5]

        # Rerank bằng Gemini Multimodal Reranker
        try:
            reranked = visual_product_reranker.rerank_products(
                image_bytes=image_bytes,
                candidates=top_fb_candidates,
                user_message=user_message,
                top_k=3,
            )
            if reranked:
                best = reranked[0]
                raw_rerank = best.get("rerank_score")
                score_val = float(raw_rerank) if raw_rerank is not None else 0.0

                logger.info(
                    "  ├── [VisualFallback:Reranked] Ứng viên thị giác tốt nhất: [%s] %s | Brand: %s | Điểm Rerank: %.2f",
                    best.get("product_id"),
                    best.get("name"),
                    best.get("brand_name"),
                    score_val,
                )

                # Chỉ chấp nhận nếu điểm Rerank >= 0.85 (chứng minh khớp thị giác hoàn toàn)
                # và điểm phải vượt trội hơn điểm vòng 1
                if score_val >= 0.85 and score_val > previous_best_score:
                    logger.info(
                        "  ├── [VisualFallback:Accepted] Phase 2 Visual Search cứu lại thành công sản phẩm: [%s] %s | Brand: %s (%.2f > %.2f)",
                        best.get("product_id"),
                        best.get("name"),
                        best.get("brand_name"),
                        score_val,
                        previous_best_score,
                    )
                    return {
                        "product_id": best.get("product_id"),
                        "name": best.get("name"),
                        "brand": best.get("brand_name"),
                        "brand_id": best.get("brand_id"),
                        "primary_image_url": best.get("primary_image_url"),
                        "detail_url": best.get("detail_url"),
                        "rental_price": best.get("rental_price"),
                        "sale_price": best.get("sale_price"),
                        "confidence_score": score_val,
                        "matched_queries": fb_candidates[best["product_id"]]["matches"],
                    }
        except Exception as e:
            logger.warning("[VisualFallback:Warning] Lỗi khi Rerank ứng viên Fallback: %s", e)

        return None


# Khởi tạo singleton service
rentzy_catalog_service = RentzyCatalogService()
