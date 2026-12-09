"""
Rentzy Catalog Grounding Service.
Truy vấn trực tiếp kho sản phẩm và danh mục thời trang của Rentzy qua Public Consumer API (https://api.rentzy.vn).
Đảm bảo định vị thương hiệu và mẫu thiết kế chuẩn xác 100% theo hệ thống của Rentzy (Rentzy-Centric Grounding).
"""

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import httpx

from app.core.config import settings
from app.services.rentzy_brands import rentzy_brand_service, normalize_brand_key
from app.services.brand_resolution import is_brand_identity_verified, resolve_brand_override
from app.services.reranker import visual_product_reranker
from app.services.rentzy_urls import build_rentzy_product_url
from app.services.visual_fingerprint import visual_fingerprint_service

logger = logging.getLogger(__name__)


def normalize_available_sizes(raw_sizes: Any) -> List[str]:
    sizes: List[str] = []
    if isinstance(raw_sizes, (str, dict)):
        raw_sizes = [raw_sizes]
    for item in raw_sizes or []:
        if isinstance(item, dict):
            value = item.get("name") or item.get("size") or item.get("label")
        else:
            value = item
        clean = str(value or "").strip().upper()
        if clean and clean not in sizes:
            sizes.append(clean)
    return sizes


def catalog_availability_fields(raw_item: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize Rentzy API `isComing` flag into backend availability fields."""
    is_coming = bool(raw_item.get("isComing"))
    return {
        "is_coming": is_coming,
        "availability_status": "coming_soon" if is_coming else "available",
    }


def collect_brand_override_evidence(
    analysis_data: Dict[str, Any],
    candidate: Dict[str, Any],
) -> List[str]:
    """Collect corroborating signals without relying on visual score alone."""
    evidence: List[str] = []
    candidate_id = candidate.get("product_id")
    direct_ids = {str(pid) for pid in (analysis_data.get("lens_rentzy_product_ids") or [])}
    if candidate.get("is_direct_lens_match") or str(candidate_id) in direct_ids:
        evidence.append("direct_rentzy_product")
    if candidate.get("image_bytes_exact_match"):
        evidence.append("exact_image_bytes")
    if candidate.get("visual_fingerprint_verified"):
        evidence.append("perceptual_image_match")
    recall_distance = candidate.get("catalog_recall_distance")
    if recall_distance is not None and float(recall_distance) <= settings.CATALOG_FINGERPRINT_RECALL_DISTANCE:
        evidence.append("catalog_fingerprint_recall")
    if candidate.get("same_lookbook"):
        evidence.append("same_lookbook")
    embedding_score = float(candidate.get("catalog_embedding_score") or 0.0)
    if embedding_score >= settings.CATALOG_VISUAL_IDENTITY_MIN_SCORE:
        evidence.append("catalog_embedding_match")

    candidate_brand = candidate.get("brand_name") or candidate.get("brand")
    logo_text = analysis_data.get("detected_logo_or_text")
    logo_brand = rentzy_brand_service.match_brand(str(logo_text or "")) if logo_text else None
    if logo_brand and rentzy_brand_service.are_brands_compatible(logo_brand.get("name"), candidate_brand):
        evidence.append("garment_ocr")

    model_name = sanitize_catalog_model_name(analysis_data.get("model_name"))
    model_tokens = {
        normalize_brand_key(token)
        for token in extract_distinctive_model_tokens(model_name)
        if normalize_brand_key(token)
    }
    candidate_name = normalize_brand_key(str(candidate.get("name") or ""))
    if len([token for token in model_tokens if token in candidate_name]) >= 2:
        evidence.append("model_name_match")
    elif (
        float(candidate.get("catalog_model_similarity") or 0.0)
        >= settings.CATALOG_MODEL_MATCH_MIN_SCORE
        and int(candidate.get("catalog_model_matched_tokens") or 0)
        >= settings.CATALOG_MODEL_MATCH_MIN_TOKENS
    ):
        evidence.append("model_name_match")

    return list(dict.fromkeys(evidence))


def has_corroborated_exact_identity(candidate: Dict[str, Any], evidence: List[str]) -> bool:
    """Require an exact visual verdict plus independent first-party evidence."""
    if not bool(candidate.get("is_exact_design_match", False)):
        return False
    if bool(candidate.get("major_mismatch", False)):
        return False
    strong_first_party = {
        "direct_rentzy_product",
        "exact_image_bytes",
        "perceptual_image_match",
        "regional_perceptual_match",
    }
    if strong_first_party.intersection(evidence):
        return True
    # Neither signal is authoritative alone. Together they independently tie
    # the uploaded image and the externally observed model name to one Rentzy
    # catalog record, which is strong enough for an exact reranker verdict.
    evidence_set = set(evidence)
    if {"catalog_fingerprint_recall", "model_name_match"}.issubset(evidence_set):
        return True
    return "catalog_embedding_match" in evidence_set and bool(
        evidence_set.intersection({
            "model_name_match",
            "catalog_fingerprint_recall",
            "same_lookbook",
            "garment_ocr",
        })
    )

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


def sanitize_catalog_model_name(value: Optional[str]) -> str:
    """Remove prices, sale copy, handles and size labels from model queries."""
    clean = str(value or "")
    clean = re.sub(r"(?<![\w.])@[A-Za-z0-9][A-Za-z0-9._-]{2,34}", " ", clean)
    clean = re.sub(r"\bsize(?:\s*(?:xs|s|m|l|xl|xxl|\d+))?\b", " ", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\b\d+\s*(?:tr|triệu|k|nghìn)(?:\s*\d+)?\b", " ", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\b(?:pass|sale|giá)\s*[:=-]?\s*\d+(?:[.,]\d+)?\b", " ", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\b\d{3,}\b", " ", clean)
    clean = " ".join(clean.split()).strip(" -|•:")
    return "" if normalize_brand_key(clean) in {"set", "dress", "dam", "vay", "ao"} else clean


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
        # Chi tiết may mặc & thể thao phổ thông
        "ribbon", "point", "longsleeve", "long", "short", "sleeve", "sleeves", "sleeved",
        "tshirt", "shirt", "collar", "neck", "mock", "polo", "golf", "tennis", "sport", "sports",
        "athletic", "tee", "knit", "knitted", "stretch", "elastic", "no", "phoi", "tron", "thun",
        # Màu sắc & chất liệu phổ thông
        "trang", "den", "do", "xanh", "vang", "tim", "hong", "nau", "cam", "be", "kem", "bac",
        "white", "black", "red", "blue", "yellow", "purple", "pink", "brown", "orange", "cream", "gold", "silver",
        "lua", "to", "voan", "ren", "tafta", "tweed", "nhung", "cotton", "chiffon", "satin", "silk",
        # Từ đệm & thuật ngữ tiếng Việt phổ thông
        "and", "with", "the", "for", "by", "of", "in", "a", "an", "phoi", "dinh", "kem", "hoa",
        "cach", "tan", "thue", "theu", "moi", "dep", "cao", "cap", "xinh", "sang", "trong", "quy",
        "phai", "dang", "suong", "om", "xoe", "kieu", "mau", "thiet", "ke", "truyen", "thong",
    }

    for w in words_orig:
        w_clean = re.sub(r"^[^\w]+|[^\w]+$", "", w)
        w_norm = normalize_brand_key(w_clean)
        if len(w_norm) >= 4 and w_norm not in GENERIC_FASHION_TOKENS:
            tokens.append(w_clean)

    return tokens


def catalog_model_name_similarity(model_name: str, candidate_name: str) -> Tuple[float, int]:
    """Fuzzy token similarity for model names, independent of brand and language."""
    query_tokens = [
        normalize_brand_key(token)
        for token in extract_distinctive_model_tokens(sanitize_catalog_model_name(model_name))
        if normalize_brand_key(token)
    ]
    candidate_tokens = [
        normalize_brand_key(token)
        for token in extract_distinctive_model_tokens(str(candidate_name or ""))
        if normalize_brand_key(token)
    ]
    if not query_tokens or not candidate_tokens:
        return 0.0, 0

    remaining = list(dict.fromkeys(candidate_tokens))
    matched = 0
    quality = 0.0
    for query_token in dict.fromkeys(query_tokens):
        if not remaining:
            break
        best_token = max(
            remaining,
            key=lambda token: SequenceMatcher(None, query_token, token).ratio(),
        )
        ratio = SequenceMatcher(None, query_token, best_token).ratio()
        if ratio < 0.78:
            continue
        matched += 1
        quality += ratio
        remaining.remove(best_token)

    denominator = max(1, len(set(query_tokens)))
    coverage = matched / denominator
    average_quality = quality / matched if matched else 0.0
    return round(coverage * average_quality, 4), matched


class RentzyCatalogService:
    """Service tra cứu và đối chiếu sản phẩm thời trang trực tiếp trên kho Rentzy."""

    def __init__(self, base_url: str = "https://api.rentzy.vn", timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._search_url = f"{self.base_url}/v1/consumer/product/list"
        self._detail_url = f"{self.base_url}/v1/product/product-detail"

    def get_product_by_id(
        self,
        product_id: int,
        *,
        client: Optional[httpx.Client] = None,
    ) -> Optional[Dict[str, Any]]:
        """Truy vấn thông tin chi tiết một sản phẩm theo ID từ Rentzy API."""
        owned_client = client is None
        active_client = client or httpx.Client(timeout=self.timeout)
        try:
            url = f"{self._detail_url}/{product_id}"
            res = active_client.get(url)
            if res.status_code != 200:
                return None
            it = res.json()
            if not it or not isinstance(it, dict) or "id" not in it:
                return None

            raw_brand = it.get("brand") if isinstance(it.get("brand"), dict) else {}
            bid = raw_brand.get("id") or it.get("brandId")
            brand_info = rentzy_brand_service.get_brand_by_id(bid) if bid else None
            brand_name = (
                raw_brand.get("name")
                or (brand_info.get("name") if brand_info else None)
                or (f"Brand #{bid}" if bid else "Thương hiệu đối tác Rentzy")
            )

            img_path = it.get("primaryImageUrl") or ""
            full_img = f"https://img.rentzy.vn{img_path}" if img_path.startswith("/") else img_path
            image_paths = list(it.get("imageUrls") or [])
            image_paths.extend(
                variant.get("imageUrl")
                for variant in (it.get("variants") or [])
                if isinstance(variant, dict) and variant.get("imageUrl")
            )
            image_urls = list(dict.fromkeys(
                f"https://img.rentzy.vn{path}" if str(path).startswith("/") else str(path)
                for path in image_paths
                if path
            ))
            available_sizes = [
                item.get("size")
                for item in (it.get("attributeSerials") or [])
                if isinstance(item, dict) and item.get("size")
            ]
            if not available_sizes:
                available_sizes = normalize_available_sizes(it.get("availableSizes") or it.get("sizes"))

            return {
                "product_id": it.get("id"),
                "name": it.get("name"),
                "product_code": it.get("productCode"),
                "brand_id": bid,
                "brand_name": brand_name,
                "brand": brand_name,
                "category_id": it.get("categoryId"),
                "category": it.get("category") or it.get("categoryName") or "Đầm",
                "description": it.get("description", "") or "",
                "primary_image_url": full_img,
                "image_urls": image_urls,
                "detail_url": build_rentzy_product_url(it.get("id"), it.get("name")),
                "rental_price": it.get("rentalPrice"),
                "sale_price": it.get("salePrice"),
                "original_price": it.get("originalPrice"),
                "available_sizes": normalize_available_sizes(available_sizes),
                **catalog_availability_fields(it),
            }
        except Exception as exc:
            logger.warning("[RentzyCatalog:Error] Lỗi khi tra cứu product ID %s: %s", product_id, exc)
            return None
        finally:
            if owned_client:
                active_client.close()

    def _catalog_pages(self, client: httpx.Client, page_size: int, max_pages: int):
        """Fetch bounded groups of pages when the API supplies a reliable total."""
        def fetch(page: int):
            response = client.post(
                self._search_url,
                json={"search": "", "pagination": {"page": page, "pageSize": page_size}},
            )
            response.raise_for_status()
            data = response.json()
            items = data.get("items", []) if isinstance(data, dict) else []
            if not items and isinstance(data, dict) and isinstance(data.get("data"), dict):
                items = data["data"].get("items", []) or data["data"].get("content", []) or []
            return page, data, items

        first = fetch(1)
        yield first
        data, items = first[1], first[2]
        total = data.get("total") if isinstance(data, dict) else None
        if total is None and isinstance(data, dict) and isinstance(data.get("pagination"), dict):
            total = data["pagination"].get("total")
        try:
            total = int(total or 0)
        except (TypeError, ValueError):
            total = 0
        if not items:
            return
        if total > 0:
            effective_page_size = min(len(items), 10)
            last_page = min(max_pages, (total + effective_page_size - 1) // effective_page_size)
            with ThreadPoolExecutor(max_workers=3) as executor:
                for start in range(2, last_page + 1, 3):
                    pages = list(range(start, min(start + 3, last_page + 1)))
                    for result in executor.map(fetch, pages):
                        yield result
        else:
            for page in range(2, max_pages + 1):
                result = fetch(page)
                if not result[2]:
                    break
                yield result
                if len(result[2]) < 10:
                    break

    def list_all_products(
        self,
        page_size: int = 10,
        max_pages: int = 2000,
        progress_callback: Optional[Callable[[int, int, Optional[int]], None]] = None,
    ) -> List[Dict[str, Any]]:
        """Read the complete live catalog for background fingerprint sync.

        This uses the same consumer endpoint as keyword search but deliberately
        sends an empty search term.  It is never called in the user request path.
        """
        products: List[Dict[str, Any]] = []
        seen_ids = set()
        listing_started = time.perf_counter()
        expected_total = None
        with httpx.Client(timeout=max(self.timeout, 20.0)) as client:
            for page, data, raw_items in self._catalog_pages(client, page_size, max_pages):
                if not raw_items:
                    break

                for item in raw_items:
                    product_id = item.get("id")
                    if product_id is None or str(product_id) in seen_ids:
                        continue
                    seen_ids.add(str(product_id))
                    brand_id = item.get("brandId")
                    brand_info = rentzy_brand_service.get_brand_by_id(brand_id) if brand_id else None
                    brand_name = brand_info.get("name") if brand_info else item.get("brandName")
                    primary_path = item.get("primaryImageUrl") or ""
                    primary_url = (
                        f"https://img.rentzy.vn{primary_path}"
                        if str(primary_path).startswith("/")
                        else str(primary_path)
                    )
                    image_urls = [
                        f"https://img.rentzy.vn{path}" if str(path).startswith("/") else str(path)
                        for path in (item.get("imageUrls") or [])
                        if path
                    ]
                    products.append({
                        "product_id": product_id,
                        "name": item.get("name") or f"Sản phẩm {product_id}",
                        "brand_id": brand_id,
                        "brand_name": brand_name,
                        "brand": brand_name,
                        "category": item.get("categoryName") or "Đầm",
                        "description": item.get("description") or "",
                        "primary_image_url": primary_url or None,
                        "image_urls": image_urls,
                        "detail_url": build_rentzy_product_url(product_id, item.get("name")),
                        "rental_price": item.get("rentalPrice"),
                        "sale_price": item.get("salePrice"),
                        "source_updated_at": item.get("updatedAt") or item.get("modifiedAt"),
                        **catalog_availability_fields(item),
                    })

                total = data.get("total") if isinstance(data, dict) else None
                if total is None and isinstance(data, dict) and isinstance(data.get("pagination"), dict):
                    total = data["pagination"].get("total")
                if total:
                    expected_total = int(total)
                if page == 1 or page % 20 == 0:
                    logger.info(
                        "[RentzyCatalog:Listing] page=%d products=%d total=%s elapsed=%.1fs",
                        page, len(seen_ids), expected_total or "unknown",
                        time.perf_counter() - listing_started,
                    )
                    if progress_callback:
                        progress_callback(page, len(seen_ids), expected_total)
                if total and len(seen_ids) >= int(total):
                    break
        if expected_total and len(seen_ids) < expected_total:
            raise RuntimeError(
                f"Incomplete catalog listing: {len(seen_ids)}/{expected_total} products"
            )
        if progress_callback:
            progress_callback(page if products else 0, len(seen_ids), expected_total)

        if not products:
            # Some deployments reject an empty search term. Fall back to the
            # dynamic Rentzy brand registry so coverage remains complete without
            # embedding any brand-specific constants in code.
            logger.warning(
                "[RentzyCatalog:FullListFallback] Empty catalog listing; quét theo danh bạ brand động"
            )
            for brand in rentzy_brand_service.get_all_brands():
                brand_name = str(brand.get("name") or "").strip()
                if not brand_name:
                    continue
                for product in self.search_products(
                    brand_name,
                    page=1,
                    page_size=100,
                    max_pages=50,
                ):
                    product_id = str(product.get("product_id"))
                    if not product_id or product_id in seen_ids:
                        continue
                    seen_ids.add(product_id)
                    products.append(product)

        return products

    def list_catalog_brand_references(
        self,
        page_size: int = 10,
        max_pages: int = 2000,
        progress_callback: Optional[Callable[[int, int, Optional[int]], None]] = None,
    ) -> Dict[int, Optional[str]]:
        """Return brand IDs referenced by the live catalog without JIT lookups.

        The brand API currently reports a total but does not expose reliable
        pagination. Product references provide sparse, authoritative IDs and
        avoid scanning an assumed numeric range.
        """
        brands: Dict[int, Optional[str]] = {}
        seen_products: Set[str] = set()
        expected_total = None
        with httpx.Client(timeout=max(self.timeout, 20.0)) as client:
            for page, data, raw_items in self._catalog_pages(client, page_size, max_pages):
                if not raw_items:
                    break

                for item in raw_items:
                    product_id = item.get("id")
                    if product_id is not None:
                        seen_products.add(str(product_id))
                    raw_brand = item.get("brand") if isinstance(item.get("brand"), dict) else {}
                    brand_id = raw_brand.get("id") or item.get("brandId")
                    if brand_id is None:
                        continue
                    try:
                        bid = int(brand_id)
                    except (TypeError, ValueError):
                        continue
                    brands[bid] = raw_brand.get("name") or item.get("brandName") or brands.get(bid)

                total = data.get("total") if isinstance(data, dict) else None
                if total is None and isinstance(data, dict) and isinstance(data.get("pagination"), dict):
                    total = data["pagination"].get("total")
                if total:
                    expected_total = int(total)
                if progress_callback and (page == 1 or page % 10 == 0):
                    progress_callback(
                        len(seen_products),
                        len(brands),
                        int(total) if total is not None else None,
                    )
                if total and len(seen_products) >= int(total):
                    break
        if expected_total and len(seen_products) < expected_total:
            raise RuntimeError(
                f"Incomplete brand discovery: {len(seen_products)}/{expected_total} products"
            )
        if progress_callback:
            progress_callback(len(seen_products), len(brands), None)
        return brands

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
                        logger.warning("[RentzyCatalog:Search] query_length=%d page=%d http_status=%d", len(clean_query), current_page, res.status_code)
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
                        image_urls = [
                            f"https://img.rentzy.vn{path}" if str(path).startswith("/") else str(path)
                            for path in (it.get("imageUrls") or [])
                            if path
                        ]

                        all_results.append({
                            "product_id": pid,
                            "name": it.get("name"),
                            "product_code": it.get("productCode"),
                            "brand_id": bid,
                            "brand_name": brand_name,
                            "category_id": it.get("categoryId"),
                            "category": it.get("categoryName") or "Đầm",
                            "color": it.get("colorName") or it.get("color") or clean_query,
                            "description": it.get("description", "") or "",
                            "primary_image_url": full_img,
                            "image_urls": image_urls,
                            "detail_url": build_rentzy_product_url(pid, it.get("name")),
                            "product_detail_url": build_rentzy_product_url(pid, it.get("name")),
                            "rental_price": it.get("rentalPrice"),
                            "sale_price": it.get("salePrice"),
                            "original_price": it.get("originalPrice"),
                            "available_sizes": normalize_available_sizes(
                                it.get("availableSizes") or it.get("sizes")
                            ),
                            **catalog_availability_fields(it),
                            "status": "active",
                            "similarity_score": 0.0,
                        })

                    total = data.get("total", 0)
                    if (total and len(seen_pids) >= total) or len(raw_items) < 10:
                        break

                    current_page += 1

            return all_results

        except Exception as exc:
            logger.warning("[RentzyCatalog:SearchError] query_length=%d error_type=%s", len(clean_query), type(exc).__name__)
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

        model_name = sanitize_catalog_model_name(analysis_data.get("model_name"))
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

            # 5. Các từ khóa tìm kiếm tiếng Việt từ Gemini Vision
            for k in analysis_data.get("search_keywords", []):
                if isinstance(k, str) and len(k.split()) >= 2 and any(ord(char) > 127 for char in k):
                    queries.append(k)

            # 6. Các phong cách & danh mục cốt lõi (Golf, Vest, Áo dài, Dạ hội, Peplum, Corset...)
            search_blob_kw = f"{category} {model_name} {' '.join(str(k) for k in analysis_data.get('search_keywords') or [])}".lower()
            theme_map = [
                (["golf", "tennis"], ["chân váy golf", "áo golf", "golf"]),
                (["vest", "blazer", "công sở"], ["áo vest", "chân váy vest", "vest"]),
                (["áo dài", "ao dai"], ["áo dài"]),
                (["dạ hội", "gala"], ["đầm dạ hội"]),
                (["dự tiệc", "party"], ["đầm dự tiệc"]),
                (["corset"], ["đầm corset", "áo corset"]),
                (["peplum"], ["áo peplum"]),
            ]
            for triggers, queries_to_add in theme_map:
                if any(t in search_blob_kw for t in triggers):
                    queries.extend(queries_to_add)

            # 7. Truy vấn kết hợp Phân loại + Màu sắc chủ đạo (VD: "chân váy trắng", "áo golf đen")
            main_col = str(analysis_data.get("main_color") or "").lower()
            if category and main_col:
                first_color = main_col.split()[0] if main_col else ""
                if first_color and len(first_color) >= 2:
                    queries.append(f"{category} {first_color}")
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
        INVALID_SINGLE_WORDS = {
            "cách", "cach", "tân", "tan", "thuê", "thue", "thêu", "theu", "mẫu", "mau",
            "thiết", "thiet", "kế", "ke", "mới", "moi", "đẹp", "dep", "set", "dáng", "dang",
            "suông", "suong", "cao", "cấp", "cap", "xinh", "sang", "chất", "chat"
        }
        for q in queries:
            q_clean = " ".join(q.split())
            if not q_clean:
                continue
            # Lọc bỏ các từ đơn lẻ vô nghĩa
            if len(q_clean.split()) == 1 and q_clean.lower() in INVALID_SINGLE_WORDS:
                continue
            if q_clean.lower() not in seen:
                seen.add(q_clean.lower())
                deduped.append(q_clean)

        return deduped[:16]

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

        # Registry membership proves only that the brand exists on Rentzy.  A
        # catalog lock requires independent identity evidence; otherwise the
        # name remains a recall hypothesis and global candidates stay eligible.
        matched_partner = rentzy_brand_service.match_brand(raw_brand) if is_known_brand else None
        is_partner_brand = bool(analysis_data.get("is_in_rentzy") or matched_partner)
        brand_source = str(analysis_data.get("brand_evidence_source") or "unverified")
        brand_confidence = float(analysis_data.get("brand_confidence") or 0.0)
        direct_lens_ids = analysis_data.get("lens_rentzy_product_ids") or []
        brand_verified = is_brand_identity_verified(
            source=brand_source,
            confidence=brand_confidence,
            # A direct product ID verifies that product's own brand, not an
            # unrelated raw hint.  Compatibility is established later after
            # the product record has been loaded.
            has_direct_rentzy_product=False,
            explicitly_verified=bool(analysis_data.get("brand_verified")),
        )
        analysis_data["brand_verified"] = brand_verified
        analysis_data["brand_lock_level"] = "verified" if brand_verified else "hypothesis"

        # A catalog fingerprint was computed offline from Rentzy's own images.
        # It is stronger than text search or multimodal reranking and must not be
        # made dependent on an external LLM being available at request time.
        verified_catalog_product = analysis_data.get("verified_catalog_product")
        if isinstance(verified_catalog_product, dict) and verified_catalog_product.get("product_id"):
            def exact_grounded(product: Dict[str, Any]) -> Dict[str, Any]:
                return {
                    "product_id": product.get("product_id"),
                    "name": product.get("name"),
                    "brand": product.get("brand_name") or product.get("brand"),
                    "brand_id": product.get("brand_id"),
                    "category": product.get("category"),
                    "primary_image_url": product.get("primary_image_url"),
                    "detail_url": product.get("detail_url") or product.get("product_detail_url"),
                    "rental_price": product.get("rental_price"),
                    "sale_price": product.get("sale_price"),
                    "confidence_score": 1.0,
                    "is_exact_design_match": True,
                    "match_level": "exact",
                    "same_garment_structure": True,
                    "major_mismatch": False,
                    "visual_fingerprint_verified": True,
                    "brand_override_allowed": True,
                    "brand_override_reason": "catalog_fingerprint_verified",
                    "brand_override_evidence": [brand_source],
                    "match_type": "exact",
                }

            grounded = exact_grounded(verified_catalog_product)
            related = [
                exact_grounded(product)
                for product in (analysis_data.get("verified_catalog_related_products") or [])
                if isinstance(product, dict) and product.get("product_id")
            ]
            grounded["related_exact_products"] = related
            logger.info(
                "  ├── [RentzyGrounding:CatalogFingerprintExact] Product=%s Brand=%s Related=%d",
                grounded.get("product_id"),
                grounded.get("brand"),
                len(related),
            )
            return grounded

        model_name = sanitize_catalog_model_name(analysis_data.get("model_name"))
        clean_model = model_name
        if clean_model:
            for g in generic_markers:
                clean_model = re.sub(re.escape(g), "", clean_model, flags=re.IGNORECASE).strip()
            if is_known_brand:
                clean_model = re.sub(re.escape(raw_brand), "", clean_model, flags=re.IGNORECASE).strip()

        queries = self.generate_search_queries(analysis_data)
        if not queries and not direct_lens_ids:
            return None

        brand_state = "BrandConfirmed" if brand_verified else "BrandHypothesis"
        logger.info(
            "  ├── [RentzyGrounding:%s] Bắt đầu tra cứu với %d queries: %s "
            "(Brand: '%s', Partner: %s, Source: %s, Confidence: %.2f)",
            brand_state,
            len(queries),
            queries[:4],
            raw_brand or "Không rõ",
            is_partner_brand,
            brand_source,
            brand_confidence,
        )

        candidates: Dict[Any, Dict[str, Any]] = {}

        # A rejected fingerprint is still valuable for recall. It is never an
        # identity by itself, but it ensures that first-party catalog products
        # survive a wrong external brand hypothesis and reach visual reranking.
        for recall_product in analysis_data.get("catalog_recall_candidates") or []:
            if not isinstance(recall_product, dict) or not recall_product.get("product_id"):
                continue
            item = dict(recall_product)
            raw_pid = item.get("product_id")
            pid = int(str(raw_pid)) if str(raw_pid).isdigit() else str(raw_pid)
            item["product_id"] = pid
            candidates[pid] = {
                "item": item,
                "matches": ["catalog:fingerprint_recall"],
                "rule_score": 0.0,
                "has_model_match": False,
                "has_catalog_recall": True,
            }

        for embedding_product in analysis_data.get("catalog_embedding_candidates") or []:
            if not isinstance(embedding_product, dict) or not embedding_product.get("product_id"):
                continue
            item = dict(embedding_product)
            raw_pid = item.get("product_id")
            pid = int(str(raw_pid)) if str(raw_pid).isdigit() else str(raw_pid)
            item["product_id"] = pid
            if pid not in candidates:
                candidates[pid] = {
                    "item": item,
                    "matches": ["catalog:visual_embedding"],
                    "rule_score": 0.0,
                    "has_model_match": False,
                    "has_catalog_embedding": True,
                }
                continue

            candidate = candidates[pid]
            candidate["matches"].append("catalog:visual_embedding")
            candidate["has_catalog_embedding"] = True
            existing_item = candidate["item"]
            if float(item.get("catalog_embedding_score") or 0.0) > float(
                existing_item.get("catalog_embedding_score") or 0.0
            ):
                existing_item["catalog_embedding_score"] = item.get("catalog_embedding_score")
                existing_item["catalog_embedding_image_url"] = item.get("catalog_embedding_image_url")
                existing_item["fingerprint_image_url"] = item.get("catalog_embedding_image_url")
            for key, value in item.items():
                if value not in (None, "", [], ()) and not existing_item.get(key):
                    existing_item[key] = value

        # A product page returned by the Rentzy-first Lens pass is the strongest
        # retrieval signal. It still goes through visual reranking before it can
        # be presented as the exact model.
        for direct_id in direct_lens_ids:
            try:
                direct_product = self.get_product_by_id(int(direct_id))
            except (TypeError, ValueError):
                direct_product = None
            if direct_product and direct_product.get("product_id"):
                pid = direct_product["product_id"]
                direct_product["is_direct_lens_match"] = True
                candidates[pid] = {
                    "item": direct_product,
                    "matches": ["lens:rentzy_direct"],
                    "rule_score": 0.0,
                    "has_model_match": True,
                    "is_direct_lens_match": True,
                }

        # A known Rentzy partner must be searched across its complete inventory,
        # not only the first two pages returned for a few text queries. Product
        # names often do not resemble the external Lens model title.
        if matched_partner:
            canonical_brand = str(matched_partner.get("name") or raw_brand).strip()
            brand_inventory = self.search_products(
                canonical_brand,
                page=1,
                page_size=10,
                max_pages=8,
            )
            brand_inventory = [
                item for item in brand_inventory
                if rentzy_brand_service.are_brands_compatible(canonical_brand, item.get("brand_name"))
            ]
            logger.info(
                "  ├── [RentzyGrounding:BrandInventory] Brand=%s ID=%s Products=%d",
                canonical_brand,
                matched_partner.get("id"),
                len(brand_inventory),
            )
            for item in brand_inventory:
                pid = item.get("product_id")
                if not pid:
                    continue
                if pid not in candidates:
                    candidates[pid] = {
                        "item": item,
                        "matches": ["brand:inventory"],
                        "rule_score": 0.0,
                        "has_model_match": False,
                    }
                else:
                    candidates[pid]["matches"].append("brand:inventory")

        model_recall_hits: Dict[Any, Dict[str, Any]] = {}
        for q in queries:
            items = self.search_products(q, page=1, page_size=10, max_pages=2)
            for it in items:
                model_similarity, model_matched_tokens = catalog_model_name_similarity(
                    clean_model or model_name,
                    str(it.get("name") or ""),
                )
                item_model_match = (
                    model_similarity >= settings.CATALOG_MODEL_MATCH_MIN_SCORE
                    and model_matched_tokens >= settings.CATALOG_MODEL_MATCH_MIN_TOKENS
                )
                if item_model_match:
                    model_recall_hits[it.get("product_id")] = {
                        "product": it.get("product_id"),
                        "brand": it.get("brand_name"),
                        "score": model_similarity,
                        "tokens": model_matched_tokens,
                    }
                # Brand Protection Guardrail:
                # 1. Nếu là truy vấn đích danh tên thương hiệu (vd: 'Hazzys', '2Fleurs', '2Fleurs vest'):
                #    BẮT BUỘC chỉ chấp nhận sản phẩm của chính thương hiệu đó.
                # 2. Nếu là truy vấn phân loại hoặc đặc trưng chung (vd: 'chân váy golf', 'áo golf', 'vest'):
                #    Cho phép các sản phẩm đối tác vào danh sách ứng viên (sản phẩm đúng thương hiệu sẽ nhận Brand Bonus +50.0).
                is_compat = rentzy_brand_service.are_brands_compatible(raw_brand, it.get("brand_name"))
                is_brand_in_query = bool(raw_brand and raw_brand.lower() in q.lower())

                if is_brand_in_query:
                    if not is_compat:
                        continue
                elif brand_verified and is_partner_brand and not item_model_match:
                    # Cho phép ứng viên thuộc phong cách chung (golf, vest, dạ hội, áo dài...) để đối chiếu thị giác đa phương thức
                    is_generic_style_query = any(w in q.lower() for w in ["golf", "vest", "blazer", "dạ hội", "áo dài", "peplum", "corset", "chân váy"])
                    if not is_compat and not is_generic_style_query:
                        continue
                elif brand_verified and is_known_brand and not item_model_match:
                    if not is_compat:
                        continue

                pid = it["product_id"]
                if pid not in candidates:
                    if item_model_match:
                        it["catalog_model_similarity"] = model_similarity
                        it["catalog_model_matched_tokens"] = model_matched_tokens
                    candidates[pid] = {
                        "item": it,
                        "matches": [q],
                        "rule_score": 0.0,
                        "has_model_match": item_model_match,
                    }
                else:
                    candidates[pid]["matches"].append(q)
                    if item_model_match:
                        candidates[pid]["has_model_match"] = True
                        existing_item = candidates[pid]["item"]
                        existing_item["catalog_model_similarity"] = max(
                            float(existing_item.get("catalog_model_similarity") or 0.0),
                            model_similarity,
                        )
                        existing_item["catalog_model_matched_tokens"] = max(
                            int(existing_item.get("catalog_model_matched_tokens") or 0),
                            model_matched_tokens,
                        )
                        # Fill API metadata without replacing the fingerprint URL.
                        for key, value in it.items():
                            if value not in (None, "", [], ()) and not existing_item.get(key):
                                existing_item[key] = value

        if model_recall_hits:
            logger.info(
                "  ├── [CatalogModelRecall] Model='%s' Matches=%s",
                clean_model or model_name,
                list(model_recall_hits.values())[:8],
            )
        logger.info(
            "  ├── [CatalogCandidateMerge] Total=%d Fingerprint=%d Embedding=%d ModelName=%d BrandInventory=%d",
            len(candidates),
            sum(1 for candidate in candidates.values() if candidate.get("has_catalog_recall")),
            sum(1 for candidate in candidates.values() if candidate.get("has_catalog_embedding")),
            len(model_recall_hits),
            sum(1 for candidate in candidates.values() if "brand:inventory" in candidate.get("matches", [])),
        )

        if not candidates:
            # Vòng 1 không tìm thấy ứng viên nào theo thương hiệu ban đầu -> Kích hoạt Phase 2 tìm kiếm theo thuộc tính thị giác
            # Vì thương hiệu ban đầu có 0 sản phẩm trên Rentzy, mở rộng tìm kiếm toàn kho để tìm sản phẩm chính xác
            # A verified identity stays protected.  An unverified hypothesis may
            # broaden, but the fallback still needs exact corroborated evidence
            # before it can replace the original brand.
            if image_bytes and not brand_verified:
                logger.info("  ├── [RentzyGrounding:Phase2] Vòng 1 có 0 ứng viên -> Kích hoạt Phase 2 Visual Attribute Search toàn kho...")
                fallback_res = self._fallback_visual_attribute_search(
                    analysis_data=analysis_data,
                    image_bytes=image_bytes,
                    user_message=user_message,
                    existing_candidates={},
                    previous_best_score=0.0,
                    is_partner_brand=False,
                    raw_brand=raw_brand,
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
            desc_raw = it.get("description", "") or ""
            desc_clean = desc_raw.split("#RENTZY")[0].split("_**RENTZY")[0]
            full_text = f"{it.get('name', '')} {desc_clean}".lower()
            score = 10.0 * len(cand["matches"])

            if cand.get("is_direct_lens_match"):
                score += 300.0

            # Ưu tiên vượt trội cho ứng viên khớp từ truy vấn tên mẫu định danh độc nhất (+100.0)
            if cand.get("has_model_match"):
                score += 100.0 * max(0.5, float(it.get("catalog_model_similarity") or 0.0))

            if cand.get("has_catalog_recall"):
                distance = float(it.get("catalog_recall_distance") or 128.0)
                score += max(0.0, settings.CATALOG_FINGERPRINT_RECALL_DISTANCE - distance) * 3.0

            if cand.get("has_catalog_embedding"):
                score += 100.0 * float(it.get("catalog_embedding_score") or 0.0)

            # A verified identity may strongly prioritize its own inventory.
            # A hypothesis receives only a small recall nudge so global visual
            # evidence can still outrank a wrong Lens/Gemini guess.
            if is_known_brand and rentzy_brand_service.are_brands_compatible(raw_brand, it.get("brand_name")):
                score += 200.0 if brand_verified else 40.0

            for c in ["nâu", "trắng", "đen", "đỏ", "xanh", "vàng", "hồng", "tím", "cam", "be", "kem"]:
                if c in color and c in full_text:
                    score += 35.0

            for m in ["lụa tơ", "lụa", "satin", "voan", "ren", "tafta", "tweed", "thun", "len", "cotton", "dệt kim", "tuytsi"]:
                if m in mat and m in full_text:
                    score += 25.0

            for d in ["đính hoa", "cổ yếm", "xếp tầng", "hở lưng", "xẻ tà", "cúp ngực", "corset", "trơn", "thun trơn"]:
                if d in details_str and d in full_text:
                    score += 30.0

            # Bonus đồng nhất phong cách chuyên biệt (golf, vest, áo dài, dạ hội...)
            for theme in ["golf", "vest", "áo dài", "dạ hội", "corset", "peplum"]:
                if theme in details_str.lower() or theme in str(analysis_data.get("category") or "").lower():
                    if theme in full_text:
                        score += 35.0

            cand["rule_score"] = score
            it["similarity_score"] = score
            candidate_list.append(it)

        # Sắp xếp ứng viên theo điểm rule
        candidate_list = sorted(candidate_list, key=lambda x: x.get("similarity_score", 0.0), reverse=True)

        same_brand_cands = [
            c for c in candidate_list
            if is_known_brand and rentzy_brand_service.are_brands_compatible(raw_brand, c.get("brand_name"))
        ]
        other_cands = [
            c for c in candidate_list
            if not (is_known_brand and rentzy_brand_service.are_brands_compatible(raw_brand, c.get("brand_name")))
        ]
        evidence_cands = [
            c for c in candidate_list
            if c.get("catalog_recall_distance") is not None
            or c.get("catalog_embedding_score") is not None
            or float(c.get("catalog_model_similarity") or 0.0) >= settings.CATALOG_MODEL_MATCH_MIN_SCORE
        ]
        ordered_seed = (
            [*evidence_cands, *same_brand_cands, *other_cands]
            if brand_verified
            else [*evidence_cands, *candidate_list]
        )
        top_candidates = []
        seen_top_ids = set()
        for item in ordered_seed:
            pid = item.get("product_id")
            if pid in seen_top_ids:
                continue
            seen_top_ids.add(pid)
            top_candidates.append(item)
            if len(top_candidates) >= 12:
                break

        # Verified brands compare their inventory; hypotheses compare the whole
        # merged pool.  A conservative unique perceptual match is deterministic
        # first-party catalog evidence and may safely resolve a wrong hint.
        fingerprint_pool = []
        seen_fingerprint_ids = set()
        for item in [*evidence_cands, *same_brand_cands, *candidate_list]:
            pid = item.get("product_id")
            if pid in seen_fingerprint_ids:
                continue
            seen_fingerprint_ids.add(pid)
            fingerprint_pool.append(item)
            if len(fingerprint_pool) >= 32:
                break
        if image_bytes and fingerprint_pool:
            try:
                fingerprint_ranking = visual_fingerprint_service.rank_products(
                    image_bytes,
                    fingerprint_pool,
                )
                # When primary thumbnails are cropped differently, compare a
                # small nearest-neighbour pool against alternate catalog images.
                if fingerprint_ranking and fingerprint_ranking[0].distance > 12:
                    nearest_ids = {match.product_id for match in fingerprint_ranking[:16]}
                    alternate_pool = [item for item in fingerprint_pool if item.get("product_id") in nearest_ids]
                    alternate_ranking = visual_fingerprint_service.rank_products(
                        image_bytes,
                        alternate_pool,
                        alternate_images=True,
                        max_alternates=4,
                    )
                    if alternate_ranking and alternate_ranking[0].distance < fingerprint_ranking[0].distance:
                        fingerprint_ranking = alternate_ranking

                product_by_id = {item.get("product_id"): item for item in candidate_list}
                fingerprint_candidates: List[Dict[str, Any]] = []
                for match in fingerprint_ranking[:8]:
                    item = product_by_id.get(match.product_id)
                    if not item:
                        continue
                    item["fingerprint_distance"] = match.distance
                    item["fingerprint_image_url"] = match.image_url
                    fingerprint_candidates.append(item)

                if fingerprint_ranking:
                    best_fp = fingerprint_ranking[0]
                    runner_distance = fingerprint_ranking[1].distance if len(fingerprint_ranking) > 1 else 128
                    is_unique_near_duplicate = (
                        best_fp.distance <= 12
                        and (best_fp.distance <= 4 or runner_distance - best_fp.distance >= 6)
                    )
                    best_item = product_by_id.get(best_fp.product_id)
                    if best_item and is_unique_near_duplicate:
                        best_item["visual_fingerprint_verified"] = True
                        logger.info(
                            "  ├── [RentzyGrounding:NearDuplicateMatched] Product=%s Distance=%d RunnerUp=%d URL=%s",
                            best_fp.product_id,
                            best_fp.distance,
                            runner_distance,
                            best_fp.image_url,
                        )

                ordered: List[Dict[str, Any]] = []
                seen_candidate_ids = set()
                prioritized_candidates = (
                    [*evidence_cands, *fingerprint_candidates, *same_brand_cands, *other_cands]
                    if brand_verified
                    else [
                        *evidence_cands,
                        *[item for item in fingerprint_candidates if item.get("visual_fingerprint_verified")],
                        *candidate_list,
                    ]
                )
                for item in prioritized_candidates:
                    pid = item.get("product_id")
                    if pid in seen_candidate_ids:
                        continue
                    seen_candidate_ids.add(pid)
                    ordered.append(item)
                top_candidates = ordered[:12]
                logger.info(
                    "  ├── [RentzyGrounding:VisualRecall] Compared=%d Shortlist=%s",
                    len(fingerprint_ranking),
                    [item.get("product_id") for item in top_candidates[:6]],
                )
            except Exception as fingerprint_error:
                logger.warning(
                    "  ├── [RentzyGrounding:VisualRecallWarning] Không thể tạo fingerprint shortlist: %s",
                    fingerprint_error,
                )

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
                    # A lookbook outfit can be represented by multiple separate
                    # SKUs (top, skirt, trousers...). Keep enough candidates for
                    # the grouping pass instead of discarding sibling pieces.
                    top_k=min(6, len(top_candidates)),
                )
                if reranked and (
                    getattr(reranked, "status", "verified") == "verified"
                    or any(item.get("visual_fingerprint_verified") for item in reranked)
                ):
                    fingerprint_exact = next(
                        (item for item in reranked if item.get("visual_fingerprint_verified")),
                        None,
                    )
                    if fingerprint_exact:
                        fingerprint_exact["rerank_score"] = max(
                            float(fingerprint_exact.get("rerank_score") or 0.0),
                            0.99,
                        )
                        fingerprint_exact["similarity_score"] = fingerprint_exact["rerank_score"]
                        fingerprint_exact["is_exact_design_match"] = True
                        fingerprint_exact["match_level"] = "exact"
                        fingerprint_exact["same_garment_structure"] = True
                        fingerprint_exact["major_mismatch"] = False
                        fingerprint_exact["rerank_reason"] = (
                            "Ảnh người dùng trùng gần như tuyệt đối với ảnh chính thức trong catalog Rentzy."
                        )
                        reranked = [fingerprint_exact] + [
                            item for item in reranked
                            if item.get("product_id") != fingerprint_exact.get("product_id")
                        ]
                    best = reranked[0]
                    raw_rerank = best.get("rerank_score")
                    score_val = float(raw_rerank) if raw_rerank is not None else 0.0

                    is_brand_compat = rentzy_brand_service.are_brands_compatible(raw_brand, best.get("brand_name"))
                    is_exact_match = bool(best.get("is_exact_design_match", False))
                    exact_evidence = collect_brand_override_evidence(analysis_data, best)
                    if is_exact_match and not has_corroborated_exact_identity(best, exact_evidence):
                        best["is_exact_design_match"] = False
                        best["match_level"] = "similar"
                        best["unverified_exact_rejected"] = True
                        is_exact_match = False
                        score_val = min(score_val, settings.CATALOG_UNVERIFIED_RERANK_MAX_SCORE)
                        best["rerank_score"] = score_val
                        best["similarity_score"] = score_val
                        logger.warning(
                            "  ├── [RentzyGrounding:ExactRejected] [%s] %s chỉ có nhận định từ reranker; hạ xuống mẫu tương tự (Evidence: %s, Score: %.2f)",
                            best.get("product_id"),
                            best.get("name"),
                            exact_evidence,
                            score_val,
                        )

                    if is_known_brand and not is_brand_compat:
                        same_brand_matches = [
                            r for r in reranked
                            if rentzy_brand_service.are_brands_compatible(raw_brand, r.get("brand_name"))
                            and float(r.get("rerank_score") or 0.0) >= 0.50
                        ]
                        previous_brand_score = max(
                            (float(r.get("rerank_score") or 0.0) for r in same_brand_matches),
                            default=0.0,
                        )
                        override_decision = resolve_brand_override(
                            brands_compatible=False,
                            initial_source=analysis_data.get("brand_evidence_source"),
                            initial_confidence=float(analysis_data.get("brand_confidence") or 0.0),
                            visual_score=score_val,
                            previous_brand_score=previous_brand_score,
                            is_exact_design_match=is_exact_match,
                            match_level=best.get("match_level"),
                            same_garment_structure=best.get("same_garment_structure"),
                            major_mismatch=bool(best.get("major_mismatch", False)),
                            independent_evidence=collect_brand_override_evidence(analysis_data, best),
                        )
                        best["brand_override_allowed"] = override_decision.allowed
                        best["brand_override_reason"] = override_decision.reason
                        best["brand_override_evidence"] = list(override_decision.evidence)

                        if override_decision.allowed:
                            logger.info(
                                "  ├── [RentzyGrounding:BrandRecovered] Cho phép đổi '%s' sang '%s' (Score: %.2f, Evidence: %s)",
                                raw_brand,
                                best.get("brand_name"),
                                score_val,
                                list(override_decision.evidence),
                            )
                        else:
                            logger.warning(
                                "  ├── [RentzyGrounding:BrandOverrideRejected] Giữ brand '%s'; ứng viên [%s] %s (%s) chỉ là cross-brand candidate (Score: %.2f, Reason: %s, Evidence: %s)",
                                raw_brand,
                                best.get("product_id"),
                                best.get("name"),
                                best.get("brand_name"),
                                score_val,
                                override_decision.reason,
                                list(override_decision.evidence),
                            )
                            if brand_verified and same_brand_matches:
                                best = same_brand_matches[0]
                                score_val = float(best.get("rerank_score") or 0.0)
                                is_brand_compat = True
                                is_exact_match = bool(best.get("is_exact_design_match", False))
                                logger.info(
                                    "  ├── [RentzyGrounding:SameBrandFallback] Chọn sản phẩm đúng thương hiệu đối tác '%s': [%s] %s (Điểm Rerank: %.2f)",
                                    raw_brand,
                                    best.get("product_id"),
                                    best.get("name"),
                                    score_val,
                                )
                            else:
                                # A rejected cross-brand candidate is not safe
                                # enough to surface when no same-brand catalog
                                # alternative exists.
                                return None

                    logger.info(
                        "  ├── [RentzyGrounding:Reranked] Mẫu sản phẩm hàng đầu Rentzy: [%s] %s | Brand: %s | Điểm Rerank: %.2f",
                        best.get("product_id"),
                        best.get("name"),
                        best.get("brand_name"),
                        score_val,
                    )
                    min_score = 0.65 if (brand_verified and is_brand_compat) else 0.80
                    is_confident = (score_val >= min_score if score_val <= 1.0 else score_val >= min_score * 100.0)

                    # A same-brand result cannot self-validate a weak hint merely
                    # because that brand exists in the registry.  Promote the
                    # hypothesis only after an exact structural match plus an
                    # independent catalog/image/model signal.
                    if is_known_brand and is_brand_compat and not brand_verified:
                        hypothesis_evidence = collect_brand_override_evidence(analysis_data, best)
                        hypothesis_verified = has_corroborated_exact_identity(
                            best,
                            hypothesis_evidence,
                        )
                        is_confident = is_confident and hypothesis_verified
                        if hypothesis_verified:
                            brand_verified = True
                            analysis_data["brand_verified"] = True
                            analysis_data["brand_lock_level"] = "verified"
                            analysis_data["brand_evidence_source"] = "rentzy_catalog_exact"
                            logger.info(
                                "  ├── [RentzyGrounding:BrandConfirmed] Hypothesis '%s' được xác minh bởi exact catalog evidence: %s",
                                raw_brand,
                                hypothesis_evidence,
                            )
                        else:
                            analysis_data["brand_hypothesis_rejected"] = True
                            logger.warning(
                                "  ├── [RentzyGrounding:BrandRejectedByInventory] Hypothesis '%s' không có exact corroborated match (Score: %.2f)",
                                raw_brand,
                                score_val,
                            )

                    # Phase 2 Trigger: Nếu điểm Rerank vòng 1 < 0.85 và có tên mẫu cụ thể, thử mở rộng tìm kiếm theo thuộc tính thị giác
                    # để đảm bảo không bỏ sót sản phẩm chuẩn xác hơn từ thương hiệu thực sự
                    should_expand_hypothesis = not brand_verified and not is_confident
                    should_expand_low_score = score_val < 0.85 and (
                        not brand_verified or not is_known_brand or (clean_model and len(clean_model) >= 3)
                    )
                    if image_bytes and (should_expand_hypothesis or should_expand_low_score):
                        logger.info("  ├── [RentzyGrounding:Phase2] Điểm Rerank vòng 1 là %.2f < 0.85 -> Thử tìm kiếm mở rộng theo thuộc tính thị giác (Phase 2)...", score_val)
                        fallback_res = self._fallback_visual_attribute_search(
                            analysis_data=analysis_data,
                            image_bytes=image_bytes,
                            user_message=user_message,
                            existing_candidates=candidates,
                            previous_best_score=score_val,
                            is_partner_brand=brand_verified,
                            raw_brand=raw_brand,
                        )
                        if fallback_res:
                            return fallback_res

                    if is_confident:
                        grounded = {
                            "product_id": best.get("product_id"),
                            "name": best.get("name"),
                            "brand": best.get("brand_name"),
                            "brand_id": best.get("brand_id"),
                            "category": best.get("category"),
                            "primary_image_url": best.get("primary_image_url"),
                            "detail_url": best.get("detail_url"),
                            "rental_price": best.get("rental_price"),
                            "sale_price": best.get("sale_price"),
                            "original_price": best.get("original_price"),
                            "available_sizes": best.get("available_sizes") or [],
                            "description": best.get("description") or "",
                            "confidence_score": score_val,
                            "rerank_reason": best.get("rerank_reason"),
                            "is_exact_design_match": best.get("is_exact_design_match", False),
                            "match_level": best.get("match_level"),
                            "same_garment_structure": best.get("same_garment_structure"),
                            "same_lookbook": best.get("same_lookbook", False),
                            "major_mismatch": best.get("major_mismatch", False),
                            "matched_features": best.get("matched_features") or [],
                            "mismatched_features": best.get("mismatched_features") or [],
                            "brand_override_allowed": best.get("brand_override_allowed"),
                            "brand_override_reason": best.get("brand_override_reason"),
                            "brand_override_evidence": best.get("brand_override_evidence") or [],
                            "matched_queries": candidates[best["product_id"]]["matches"],
                        }

                        # The same official lookbook image is often reused for
                        # every sellable component of an outfit. Once one SKU is
                        # visually verified as exact, identical image bytes from
                        # the same brand are deterministic evidence that sibling
                        # SKUs belong to that exact outfit. Never propagate this
                        # signal across brands.
                        related_exact_products = []
                        best_hash = best.get("candidate_image_hash")
                        if is_exact_match and score_val >= 0.85 and best_hash:
                            for sibling in reranked:
                                if sibling.get("product_id") == best.get("product_id"):
                                    continue
                                if sibling.get("candidate_image_hash") != best_hash:
                                    continue
                                if not rentzy_brand_service.are_brands_compatible(
                                    best.get("brand_name"), sibling.get("brand_name")
                                ):
                                    continue

                                sibling_score = max(
                                    score_val,
                                    float(sibling.get("rerank_score") or 0.0),
                                )
                                sibling_id = sibling.get("product_id")
                                related_exact_products.append({
                                    "product_id": sibling_id,
                                    "name": sibling.get("name"),
                                    "brand": sibling.get("brand_name"),
                                    "brand_id": sibling.get("brand_id"),
                                    "category": sibling.get("category"),
                                    "primary_image_url": sibling.get("primary_image_url"),
                                    "detail_url": sibling.get("detail_url"),
                                    "rental_price": sibling.get("rental_price"),
                                    "sale_price": sibling.get("sale_price"),
                                    "original_price": sibling.get("original_price"),
                                    "available_sizes": sibling.get("available_sizes") or [],
                                    "description": sibling.get("description") or "",
                                    "confidence_score": sibling_score,
                                    "rerank_reason": (
                                        "Cùng ảnh lookbook chính thức và cùng thương hiệu với "
                                        "sản phẩm đã được xác minh trong outfit."
                                    ),
                                    "is_exact_design_match": True,
                                    "matched_queries": candidates.get(sibling_id, {}).get("matches", []),
                                    "match_type": "exact",
                                })

                        if related_exact_products:
                            grounded["related_exact_products"] = related_exact_products[:3]
                            logger.info(
                                "  ├── [RentzyGrounding:OutfitGroup] Xác minh %d SKU cùng ảnh lookbook, cùng thương hiệu trong một outfit",
                                1 + len(grounded["related_exact_products"]),
                            )

                        return grounded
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
        is_partner_brand: bool = False,
        raw_brand: str = "",
    ) -> Optional[Dict[str, Any]]:
        """
        Phase 2 Fallback: Mở rộng tìm kiếm theo các đặc trưng thị giác cốt lõi (Visual Attributes)
        trên toàn bộ kho Rentzy kèm Brand Protection Guardrail.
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

        # 1. Ưu tiên cao nhất: Các phong cách & danh mục cốt lõi (Golf, Vest, Áo dài, Dạ hội, Peplum, Corset...)
        cat = str(analysis_data.get("category") or "").strip()
        theme_map = [
            (["golf", "tennis"], ["chân váy golf", "áo golf", "golf"]),
            (["vest", "blazer", "công sở"], ["áo vest", "chân váy vest", "vest", "blazer"]),
            (["áo dài", "ao dai"], ["áo dài"]),
            (["dạ hội", "gala"], ["đầm dạ hội"]),
            (["dự tiệc", "party"], ["đầm dự tiệc"]),
            (["corset"], ["đầm corset", "áo corset", "corset"]),
            (["peplum"], ["áo peplum", "peplum"]),
        ]
        search_blob = f"{cat} {details_str} {' '.join(str(k) for k in keywords)}".lower()
        for triggers, queries_to_add in theme_map:
            if any(t in search_blob for t in triggers):
                v_queries.extend(queries_to_add)

        # 2. search_keywords từ Gemini Vision (tiếng Việt chuyên ngành)
        for k in keywords:
            if isinstance(k, str) and len(k.strip()) >= 2:
                k_clean = k.strip()
                v_queries.append(k_clean)

        # 3. Phân loại + Màu sắc chủ đạo (VD: "chân váy trắng", "áo golf đen", "áo vest xám")
        fashion_colors = ["kem", "trắng", "nâu", "đen", "đỏ", "xanh", "vàng", "hồng", "be", "tím", "cam", "xám"]
        matched_colors = [c for c in fashion_colors if c in color]

        if cat and not any(w in cat.lower() for w in ["trang phục", "đồ"]):
            v_queries.append(cat)
            if matched_colors:
                v_queries.append(f"{cat} {matched_colors[0]}")

        fashion_details = [
            "ngắn tà dài", "tà dài", "xẻ tà", "corset", "cúp ngực", "ren", "lụa", "cổ yếm",
            "đính hoa", "trễ vai", "hai dây", "xếp ly", "dạ hội", "golf", "áo golf", "chân váy golf",
            "thể thao", "công sở", "vest", "blazer", "áo dài", "áo kiểu"
        ]
        matched_details = [d for d in fashion_details if d in details_str or d in mat]

        # 4. Chi tiết + Màu (VD: "corset kem", "xẻ tà kem", "cúp ngực kem")
        for d in matched_details[:3]:
            for c in matched_colors[:2]:
                v_queries.append(f"{d} {c}")
                v_queries.append(f"đầm {d} {c}")
            v_queries.append(f"đầm {d}")
            v_queries.append(d)

        # 5. Chi tiết + Chi tiết (VD: "corset xẻ tà", "ren cúp ngực")
        if len(matched_details) >= 2:
            v_queries.append(f"{matched_details[0]} {matched_details[1]}")
            v_queries.append(f"đầm {matched_details[0]} {matched_details[1]}")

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

        for q in deduped_v_queries[:16]:
            items = self.search_products(q, page=1, page_size=10, max_pages=3)
            for it in items:
                pid = it["product_id"]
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

            # Bonus cho ứng viên thuộc thương hiệu đối tác chính hãng Rentzy
            if it.get("brand_name") and rentzy_brand_service.match_brand(it.get("brand_name")):
                score += 20.0

            # Bonus nếu khớp truy vấn từ ghép danh mục chuyên biệt (vd: 'chân váy golf', 'áo vest')
            for m in cand["matches"]:
                if len(m.split()) >= 2:
                    score += 10.0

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
        top_fb_candidates = fb_list[:12]

        # Rerank bằng Gemini Multimodal Reranker
        try:
            reranked = visual_product_reranker.rerank_products(
                image_bytes=image_bytes,
                candidates=top_fb_candidates,
                user_message=user_message,
                top_k=3,
            )
            if reranked and getattr(reranked, "status", "verified") == "verified":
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

                # Any named brand hypothesis may be replaced only by an exact,
                # corroborated cross-brand identity.  Verified brands use the
                # stricter threshold inside resolve_brand_override.
                is_exact_match = bool(best.get("is_exact_design_match", False))
                brands_compatible = rentzy_brand_service.are_brands_compatible(
                    raw_brand,
                    best.get("brand_name"),
                )
                candidate_evidence = collect_brand_override_evidence(analysis_data, best)
                if raw_brand and not brands_compatible:
                    override_decision = resolve_brand_override(
                        brands_compatible=False,
                        initial_source=analysis_data.get("brand_evidence_source"),
                        initial_confidence=float(analysis_data.get("brand_confidence") or 0.0),
                        visual_score=score_val,
                        previous_brand_score=previous_best_score,
                        is_exact_design_match=is_exact_match,
                        match_level=best.get("match_level"),
                        same_garment_structure=best.get("same_garment_structure"),
                        major_mismatch=bool(best.get("major_mismatch", False)),
                        independent_evidence=candidate_evidence,
                    )
                    best["brand_override_allowed"] = override_decision.allowed
                    best["brand_override_reason"] = override_decision.reason
                    best["brand_override_evidence"] = list(override_decision.evidence)
                    if not override_decision.allowed:
                        logger.warning(
                            "  ├── [VisualFallback:BrandOverrideRejected] Giữ brand '%s'; bỏ quyền ghi đè của [%s] %s (Điểm: %.2f, Reason: %s, Evidence: %s)",
                            raw_brand,
                            best.get("product_id"),
                            best.get("name"),
                            score_val,
                            override_decision.reason,
                            list(override_decision.evidence),
                        )
                        return None
                    else:
                        logger.info(
                            "  ├── [VisualFallback:BrandRecovered] Cho phép đổi '%s' sang '%s' (Điểm: %.2f, Evidence: %s)",
                            raw_brand,
                            best.get("brand_name"),
                            score_val,
                            list(override_decision.evidence),
                        )

                # A weak same-brand hypothesis also needs exact independent
                # evidence; otherwise catalog membership would validate its own
                # guess and recreate the original false-brand lock.
                if raw_brand and brands_compatible and not is_partner_brand:
                    hypothesis_verified = has_corroborated_exact_identity(
                        best,
                        candidate_evidence,
                    )
                    if not hypothesis_verified:
                        logger.warning(
                            "  ├── [VisualFallback:BrandHypothesisRejected] '%s' chưa có exact corroborated evidence (Score: %.2f)",
                            raw_brand,
                            score_val,
                        )
                        return None

                min_fb_score = 0.65 if is_partner_brand and brands_compatible else 0.80
                if score_val >= min_fb_score and score_val > previous_best_score:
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
                        "rerank_reason": best.get("rerank_reason"),
                        "is_exact_design_match": is_exact_match,
                        "match_level": best.get("match_level"),
                        "same_garment_structure": best.get("same_garment_structure"),
                        "same_lookbook": best.get("same_lookbook", False),
                        "major_mismatch": best.get("major_mismatch", False),
                        "matched_features": best.get("matched_features") or [],
                        "mismatched_features": best.get("mismatched_features") or [],
                        "brand_override_allowed": best.get("brand_override_allowed"),
                        "brand_override_reason": best.get("brand_override_reason"),
                        "brand_override_evidence": best.get("brand_override_evidence") or [],
                        "matched_queries": fb_candidates[best["product_id"]]["matches"],
                    }
        except Exception as e:
            logger.warning("[VisualFallback:Warning] Lỗi khi Rerank ứng viên Fallback: %s", e)

        return None


# Khởi tạo singleton service
rentzy_catalog_service = RentzyCatalogService()
