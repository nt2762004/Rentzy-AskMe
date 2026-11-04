"""
Service quản lý và tra cứu Danh bạ 371 Thương hiệu đối tác chính thức của Rentzy.
Đảm bảo toàn bộ nhận diện thương hiệu và phân tích trang phục của Chatbot đều được
đối chiếu chuẩn xác (Rentzy-Centric Grounding) với hệ sinh thái thương hiệu của Rentzy.
"""

import json
import logging
import os
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse, unquote

logger = logging.getLogger(__name__)

# Các từ thời trang, màu sắc, bộ phận trang phục và danh từ tiếng Việt phổ biến không được dùng làm alias nhận diện độc lập
GENERIC_BRAND_STOPWORDS = {
    # Thuật ngữ ngành may mặc & mô hình kinh doanh
    "studio", "atelier", "design", "designs", "official", "boutique",
    "store", "costume", "fashion", "garment", "apparel", "house", "house of",
    "couture", "club", "brand", "clothing", "dress", "vietnam", "vn", "by", "and",
    "the", "for", "with", "collection", "line", "shop",

    # Danh từ trang phục, chất liệu & bộ phận may mặc cơ thể (chuẩn hóa không dấu)
    "dam", "vay", "ao", "quan", "set", "bo", "khoac", "lua", "to", "voan",
    "ren", "tafta", "tweed", "cotton", "chiffon", "maxi", "midi", "mini",
    "body", "cup", "yem", "corset", "blazer", "vest", "dai", "ngan", "xoe",
    "lech", "suong", "tang", "beo", "no", "day", "chan", "tay", "co", "eo",
    "lung", "nguc", "ta", "than", "vat", "xe", "gau", "nep", "vien", "khuy",
    "cuc", "khoa", "tui", "vai", "mong", "nach", "dui", "ong",

    # Màu sắc phổ biến tiếng Việt & tiếng Anh (đã chuẩn hóa không dấu)
    "trang", "den", "do", "xanh", "vang", "tim", "hong", "nau", "xam", "cam",
    "be", "kem", "bac", "white", "black", "red", "blue", "yellow", "purple",
    "pink", "brown", "gray", "green", "mint", "gold", "silver", "cream",

    # Tính từ thẩm mỹ, phom dáng & đặc điểm may đo (đã chuẩn hóa không dấu)
    "tinh", "te", "may", "sang", "dep", "moi", "hot", "hang", "thoi", "nu", "nam",
    "xinh", "kheo", "duyen", "chat", "phom", "mau", "sac", "net", "om", "rong",
    "thanh", "lich", "quy", "phai", "kieu", "dang", "form", "ton", "khoe",
    "tre", "trung", "gon", "nang", "nhe", "thoang", "mat", "day", "mong", "mem", "muot",
    "embrace", "where", "dreams", "true", "feeling", "good", "better", "slow", "sort", "love",

    # Từ đệm, liên từ, giới từ & hư từ tiếng Việt phổ biến
    "va", "voi", "cho", "cua", "la", "co", "duoc", "khi", "nhung", "cac",
    "trong", "tren", "duoi", "ngoai", "ra", "vao", "tai", "den", "tu",
    "ve", "theo", "nhu", "hay", "hoac", "lai", "chua", "roi", "da", "se",
    "dang", "rat", "qua", "lam", "that", "cung", "luon", "de", "chi",

    # Họ và danh từ thông dụng người Việt (không được làm alias độc lập)
    "nguyen", "tran", "le", "pham", "hoang", "huynh", "phan", "vu", "vo",
    "dang", "bui", "do", "ho", "ngo", "duong", "ly", "dinh", "luong",
    "an", "binh", "hoa", "mai", "lan", "sen", "huong", "ngoc", "minh", "long",
    "hai", "nam", "bac", "trung", "dong", "tay", "nan", "tien", "hau",

    # Hành vi mua bán & động từ may mặc (không được làm alias độc lập)
    "mac", "thue", "mua", "ban", "pass", "order", "chup", "size", "freesize", "gia", "thanh", "ly", "thanhly",
}


def normalize_brand_key(text: str) -> str:
    """Chuẩn hóa chuỗi text về chữ thường, bỏ dấu và tách số/chữ để so khớp."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    # Tách giữa chữ cái và chữ số (vd: AEVA1A -> aeva 1 a, CINDY1 -> cindy 1)
    text = re.sub(r"(?<=[a-z])(?=[0-9])|(?<=[0-9])(?=[a-z])", " ", text)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return " ".join(text.split())


# Danh sách từ ghép va chạm phổ biến trong tiếng Việt/tiếng Anh đối với các brand từ đơn ngắn
COMPOUND_PHRASE_COLLISIONS: Dict[str, Set[str]] = {
    "pham": {
        "san pham", "tac pham", "my pham", "thuc pham", "an pham",
        "dong san pham", "bo san pham", "vat pham", "pham vi", "vi pham"
    },
    "cam": {
        "hoa cam", "goi cam", "cam giac", "cam hung", "tinh cam",
        "cam xuc", "dong cam", "cam on"
    },
    "basic": {
        "basic tee", "basic shirt", "basic dress", "dam basic", "ao basic",
        "kieu basic", "phom basic", "mau basic"
    },
    "that": {
        "that is", "that was", "all that", "so that", "that so",
        "that vong", "that bai", "that thu", "that tinh", "that thoat",
        "su that", "that tha", "that lung", "that day", "that eo", "that no"
    },
    "huong": {
        "xu huong", "dinh huong", "mui huong", "huong thom", "huong dan",
        "huong toi", "huong duong", "huong hoa"
    },
    "cin": {
        "cinema", "cindy"
    },
    "musa": {
        "la musa", "your musa", "yourmusa"
    },
}

# Danh mục Acronym / Monogram / Ký hiệu viết tắt & logo thêu trên trang phục đối tác Rentzy
BRAND_ACRONYMS_AND_MONOGRAMS: Dict[str, str] = {
    # Thể thao & Golf
    "aw": "Azureway Golf",
    "azureway": "Azureway Golf",
    "tpw": "Azureway Golf",  # Chữ thêu trên nón golf của Azureway
    "fl": "Fair Liar",
    "fairliar": "Fair Liar",
    "hz": "Hazzys",
    "hazzys": "Hazzys",
    "pxg": "PXG",
    "pgm": "PGM",
    "anta": "Anta",
    # Thời trang thiết kế cao cấp
    "6do": "SIXDO",
    "sixdo": "SIXDO",
    "dchic": "D.CHIC",
    "d.chic": "D.CHIC",
    "cc": "Cindy C",
    "cindyc": "Cindy C",
    "elpis": "ELPIS CLOTHING",
    "aeva": "AEVA Atelier",
    "21six": "21SIX",
    "lallure": "L'allure",
    "lavierge": "La Vierge",
    "leciel": "Le Ciel",
    "nem": "NEM Fashion",
    "ivy": "IVY moda",
    "ivymoda": "IVY moda",
}


def sanitize_url_for_brand_matching(url: str) -> str:
    """Loại bỏ các path slug kỹ thuật TMĐT khỏi URL trước khi quét thương hiệu."""
    if not url or not isinstance(url, str):
        return ""
    if not any(url.strip().lower().startswith(p) for p in ["http://", "https://", "www."]) and "/" not in url:
        return url

    try:
        parsed = urlparse(url)
        netloc = parsed.netloc.lower()
        path = unquote(parsed.path).lower()

        # Danh sách slug cấu trúc kỹ thuật TMĐT & trang chiến dịch cần lược bỏ khỏi path
        ecom_slugs = {
            "san-pham", "sanpham", "product", "products", "item", "items",
            "collections", "collection", "category", "categories", "danh-muc", "danhmuc",
            "bai-viet", "baiviet", "posts", "post", "photo", "photos", "p", "reel", "reels",
            "stories", "tv", "explore", "share", "all-categories",
            "must-have", "musthave", "lookbook", "lookbooks", "campaign", "campaigns",
            "bestseller", "bestsellers", "trending", "sale", "sales", "new-arrivals", "new-arrival"
        }

        path_segments = [s for s in path.split("/") if s and s not in ecom_slugs and not s.isdigit()]
        clean_path = " ".join(path_segments)
        return f"{netloc} {clean_path}".strip()
    except Exception:
        return url


class RentzyBrandService:
    """Service đối chiếu thương hiệu đối tác Rentzy."""

    def __init__(self, data_path: Optional[str] = None):
        if data_path:
            self.data_path = Path(data_path)
        else:
            self.data_path = Path(__file__).resolve().parent.parent / "data" / "rentzy_brands.json"

        self._brands: List[Dict[str, Any]] = []
        self._exact_map: Dict[str, Dict[str, Any]] = {}
        self._id_map: Dict[int, Dict[str, Any]] = {}
        # Alias map: normalized_alias -> brand_dict
        self._alias_map: Dict[str, Dict[str, Any]] = {}
        # Danh sách alias có độ dài giảm dần để ưu tiên so khớp chuỗi dài trước
        self._sorted_aliases: List[Tuple[str, Dict[str, Any]]] = []

        self._load_brands()

    def _fetch_brands_from_api(self) -> None:
        """Fallback: Tải danh mục thương hiệu trực tiếp từ Rentzy API nếu file snapshot bị thiếu."""
        try:
            import httpx
            url = "https://api.rentzy.vn/v1/brand"
            with httpx.Client(timeout=10.0) as client:
                res = client.get(url)
                if res.status_code == 200:
                    data = res.json()
                    items = data.get("items", []) if isinstance(data, dict) else data if isinstance(data, list) else []
                    if items:
                        self._brands = items
                        for b in self._brands:
                            if "name" in b and isinstance(b["name"], str):
                                b["name"] = b["name"].strip()
                        logger.info("[RentzyBrandService:Fallback] Đã tải dự phòng %d thương hiệu từ api.rentzy.vn", len(self._brands))
                        self._build_indexes()
                        try:
                            self.data_path.parent.mkdir(parents=True, exist_ok=True)
                            with open(self.data_path, "w", encoding="utf-8") as f:
                                json.dump(self._brands, f, ensure_ascii=False, indent=2)
                        except Exception:
                            pass
        except Exception as exc:
            logger.warning("[RentzyBrandService:FallbackError] Lỗi khi tải thương hiệu từ API: %s", exc)

    def _load_brands(self) -> None:
        """Đọc danh sách thương hiệu từ file snapshot json."""
        if not self.data_path.exists():
            logger.warning("[RentzyBrandService] Không tìm thấy file snapshot: %s. Thử tải dự phòng từ API...", self.data_path)
            self._fetch_brands_from_api()
            return

        try:
            with open(self.data_path, "r", encoding="utf-8") as f:
                self._brands = json.load(f)

            for b in self._brands:
                if "name" in b and isinstance(b["name"], str):
                    b["name"] = b["name"].strip()

            logger.info("[RentzyBrandService] Đã tải %d thương hiệu Rentzy từ %s", len(self._brands), self.data_path.name)
            self._build_indexes()
        except Exception as exc:
            logger.error("[RentzyBrandService] Lỗi khi tải file thương hiệu: %s. Thử tải dự phòng từ API...", exc)
            self._fetch_brands_from_api()

    def _build_indexes(self) -> None:
        """Xây dựng chỉ mục tìm kiếm nhanh cho các thương hiệu và alias."""
        self._exact_map.clear()
        self._id_map.clear()
        self._alias_map.clear()

        # Từ tố kinh doanh thời trang và phân khúc ngành hàng có thể lược bớt (vd: 'AEVA Atelier' -> 'aeva', 'Azureway Golf' -> 'azureway')
        safe_affixes = {
            "studio", "atelier", "design", "designs", "official", "boutique",
            "store", "costume", "fashion", "garment", "apparel", "house",
            "couture", "club", "brand", "clothing", "dress", "vietnam", "vn",
            # Ngành hàng thể thao, golf & phân khúc chuyên biệt
            "golf", "sport", "sports", "sportswear", "tennis", "active", "activewear",
            "swimwear", "beachwear", "bridal", "wedding", "homewear", "sleepwear"
        }

        for b in self._brands:
            bid = b.get("id")
            if bid is not None:
                try:
                    self._id_map[int(bid)] = b
                except (ValueError, TypeError):
                    pass

            raw_name = (b.get("name") or "").strip()
            if not raw_name:
                continue

            norm_full = normalize_brand_key(raw_name)
            if not norm_full:
                continue

            self._exact_map[norm_full] = b

            # Tạo alias từ các thành phần tên
            aliases: Set[str] = {norm_full}

            # Tách các ký tự phân cách như '/', 'by', '-', '&', 'x'
            parts = re.split(r"[/–\-&|x]|\bby\b", raw_name, flags=re.IGNORECASE)
            for part in parts:
                p_norm = normalize_brand_key(part)
                min_len = 4 if len(p_norm.split()) == 1 else 3
                if p_norm and len(p_norm) >= min_len and p_norm not in GENERIC_BRAND_STOPWORDS:
                    aliases.add(p_norm)

            # Chỉ lược bỏ các từ tố phụ trợ kinh doanh an toàn (vd: 'AEVA Atelier' -> 'aeva')
            # Không lược bỏ họ tiếng Việt hoặc từ chính để tránh tạo alias đơn lẻ nguy hiểm (vd: 'LE CIEL' không thành 'ciel')
            words = [w for w in norm_full.split() if w not in safe_affixes]
            if len(words) >= 1 and len(words) < len(norm_full.split()):
                distinctive = " ".join(words)
                min_len = 4 if len(words) == 1 else 3
                if len(distinctive) >= min_len and distinctive not in GENERIC_BRAND_STOPWORDS:
                    aliases.add(distinctive)

            # Nếu tên thương hiệu có từ 2 từ trở lên, tự động sinh thêm alias viết liền không dấu cách
            # Vd: 'La Vierge' -> 'lavierge', 'Le Ciel' -> 'leciel', 'Cindy C' -> 'cindyc'
            words_in_name = norm_full.split()
            if len(words_in_name) >= 2:
                compacted = "".join(words_in_name)
                if len(compacted) >= 4 and compacted not in GENERIC_BRAND_STOPWORDS:
                    aliases.add(compacted)

            for al in aliases:
                # Nếu chưa có hoặc ưu tiên brand có ID thấp hơn/chuẩn hơn
                if al not in self._alias_map:
                    self._alias_map[al] = b

        # Bổ sung Acronym & Monogram của đối tác vào alias map
        for acr, canonical in BRAND_ACRONYMS_AND_MONOGRAMS.items():
            norm_can = normalize_brand_key(canonical)
            target_brand = self._exact_map.get(norm_can)
            if not target_brand:
                for b in self._brands:
                    if (b.get("name") or "").lower() == canonical.lower():
                        target_brand = b
                        break
            if target_brand:
                norm_acr = normalize_brand_key(acr)
                if norm_acr not in self._alias_map:
                    self._alias_map[norm_acr] = target_brand

        # Sắp xếp các alias theo độ dài giảm dần (ưu tiên match cụm từ dài trước cụm từ ngắn)
        self._sorted_aliases = sorted(
            self._alias_map.items(),
            key=lambda x: len(x[0]),
            reverse=True,
        )

    def get_brand_by_id(self, brand_id: Optional[int]) -> Optional[Dict[str, Any]]:
        """Lấy thông tin thương hiệu Rentzy theo ID. Hỗ trợ JIT Dynamic Discovery nếu là ID mới."""
        if brand_id is None:
            return None
        try:
            bid = int(brand_id)
        except (ValueError, TypeError):
            return None

        # 1. Trả về ngay nếu đã có trong chỉ mục
        if bid in self._id_map:
            return self._id_map[bid]

        # 2. On-demand JIT fetch từ Rentzy API nếu là ID mới
        try:
            import httpx
            url = f"https://api.rentzy.vn/v1/brand/{bid}"
            with httpx.Client(timeout=4.0) as client:
                res = client.get(url)
                if res.status_code == 200:
                    b = res.json()
                    if isinstance(b, dict) and b.get("name"):
                        b["name"] = str(b["name"]).strip()
                        self._brands.append(b)
                        self._build_indexes()
                        logger.info("[RentzyBrandService:JIT] Đã nạp động thương hiệu mới ID %d: '%s'", bid, b["name"])
                        try:
                            self.data_path.parent.mkdir(parents=True, exist_ok=True)
                            with open(self.data_path, "w", encoding="utf-8") as f:
                                json.dump(self._brands, f, ensure_ascii=False, indent=2)
                        except Exception:
                            pass
                        return b
        except Exception as exc:
            logger.debug("[RentzyBrandService:JITError] Không thể nạp brand ID %d: %s", bid, exc)

        return None

    def sync_new_brands(self) -> Dict[str, Any]:
        """
        Đồng bộ toàn diện các thương hiệu mới nhất từ Rentzy API (https://api.rentzy.vn/v1/brand).
        Tự động phát hiện các brand ID chưa có trong danh bạ và nạp bổ sung.
        """
        import httpx
        logger.info("[RentzyBrandService:Sync] Bắt đầu đồng bộ danh mục thương hiệu từ Rentzy API...")
        try:
            with httpx.Client(timeout=10.0) as client:
                res = client.get("https://api.rentzy.vn/v1/brand")
                if res.status_code != 200:
                    logger.warning("[RentzyBrandService:Sync] Không thể truy vấn v1/brand (HTTP %d)", res.status_code)
                    return {"success": False, "error": f"HTTP {res.status_code}", "new_brands": 0, "total_brands": len(self._brands)}

                data = res.json()
                total = data.get("total", 0) if isinstance(data, dict) else 0

                existing_ids = set(self._id_map.keys())
                max_id = max(existing_ids) if existing_ids else total
                target_max = max(total, max_id)

                missing_ids = [bid for bid in range(1, target_max + 1) if bid not in existing_ids]

                newly_added: List[Dict[str, Any]] = []
                for bid in missing_ids:
                    try:
                        r = client.get(f"https://api.rentzy.vn/v1/brand/{bid}")
                        if r.status_code == 200:
                            b = r.json()
                            if isinstance(b, dict) and b.get("name"):
                                b["name"] = str(b["name"]).strip()
                                newly_added.append(b)
                                self._brands.append(b)
                    except Exception:
                        pass

                if newly_added:
                    self._build_indexes()
                    logger.info("[RentzyBrandService:Sync] Đã nạp thành công %d thương hiệu mới (Tổng: %d)", len(newly_added), len(self._brands))
                    try:
                        self.data_path.parent.mkdir(parents=True, exist_ok=True)
                        with open(self.data_path, "w", encoding="utf-8") as f:
                            json.dump(self._brands, f, ensure_ascii=False, indent=2)
                    except Exception as save_err:
                        logger.warning("[RentzyBrandService:Sync] Lỗi lưu cache file: %s", save_err)

                return {
                    "success": True,
                    "new_brands": len(newly_added),
                    "total_brands": len(self._brands),
                    "newly_added_names": [b["name"] for b in newly_added[:10]]
                }

        except Exception as exc:
            logger.error("[RentzyBrandService:SyncError] Lỗi khi đồng bộ thương hiệu: %s", exc)
            return {"success": False, "error": str(exc), "new_brands": 0, "total_brands": len(self._brands)}

    def get_all_brands(self) -> List[Dict[str, Any]]:
        """Trả về toàn bộ danh sách thương hiệu đối tác của Rentzy."""
        return self._brands

    def is_partner_brand(self, brand_name: Optional[str]) -> bool:
        """Kiểm tra xem tên thương hiệu có thuộc hệ thống đối tác của Rentzy hay không."""
        if not brand_name:
            return False
        norm = normalize_brand_key(brand_name)
        if norm in self._exact_map or norm in self._alias_map:
            return True
        return self.match_brand(brand_name) is not None

    def match_brand(self, text: Optional[str]) -> Optional[Dict[str, Any]]:
        """
        Dò tìm trong chuỗi văn bản (tiêu đề, URL, bài viết) xem có nhắc đến
        thương hiệu đối tác nào của Rentzy không.
        Trả về:
          dict thương hiệu chính thức (chứa 'name', 'id', 'logo', ...) hoặc None.
        """
        if not text:
            return None

        # Nếu đầu vào có dấu hiệu của URL, tiền xử lý loại bỏ các slug kỹ thuật TMĐT
        clean_input = sanitize_url_for_brand_matching(text) if ("/" in text or "http" in text.lower()) else text
        norm_text = normalize_brand_key(clean_input)

        # 1. Kiểm tra nhanh Acronym / Monogram / Logo OCR (áp dụng khi text ngắn <= 8 ký tự)
        if len(norm_text) <= 8 and norm_text in BRAND_ACRONYMS_AND_MONOGRAMS:
            target_canonical = BRAND_ACRONYMS_AND_MONOGRAMS[norm_text]
            norm_can = normalize_brand_key(target_canonical)
            if norm_can in self._exact_map:
                return self._exact_map[norm_can]
            for b in self._brands:
                if (b.get("name") or "").lower() == target_canonical.lower():
                    return b

        padded_text = f" {norm_text} "

        # Duyệt theo độ dài alias giảm dần để ưu tiên tên đầy đủ
        for alias, brand in self._sorted_aliases:
            # Match boundary word: alias phải là từ độc lập trong text
            pattern = rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
            for m in re.finditer(pattern, padded_text):
                # Kiểm tra phòng vệ va chạm từ ghép (Compound Word Protection)
                if alias in COMPOUND_PHRASE_COLLISIONS:
                    start_ctx = max(0, m.start() - 20)
                    end_ctx = min(len(padded_text), m.end() + 20)
                    ctx = padded_text[start_ctx:end_ctx]
                    if any(collision in ctx for collision in COMPOUND_PHRASE_COLLISIONS[alias]):
                        continue  # Là từ ghép tiếng Việt thông dụng (vd: 'san pham'), không phải brand
                return brand

        return None

    def match_brand_candidate(
        self,
        candidate: Optional[str],
        *,
        min_similarity: float = 0.92,
    ) -> Optional[Dict[str, Any]]:
        """Match a standalone OCR/Lens brand candidate with typo tolerance.

        This deliberately does not fuzzy-search arbitrary sentences. It is only
        for already-extracted candidate names/handles, requires a long token,
        a high similarity score and a unique winner.
        """
        exact = self.match_brand(candidate)
        if exact:
            return exact

        norm_candidate = normalize_brand_key(str(candidate or "").lstrip("@").strip())
        compact_candidate = norm_candidate.replace(" ", "")
        if len(compact_candidate) < 8 or len(compact_candidate) > 40:
            return None

        scores_by_brand: Dict[int, Tuple[float, Dict[str, Any]]] = {}
        for alias, brand in self._alias_map.items():
            compact_alias = alias.replace(" ", "")
            if len(compact_alias) < 8 or abs(len(compact_alias) - len(compact_candidate)) > 2:
                continue
            score = SequenceMatcher(None, compact_candidate, compact_alias).ratio()
            try:
                brand_key = int(brand.get("id"))
            except (TypeError, ValueError):
                brand_key = id(brand)
            previous = scores_by_brand.get(brand_key)
            if not previous or score > previous[0]:
                scores_by_brand[brand_key] = (score, brand)

        ranked = sorted(scores_by_brand.values(), key=lambda item: item[0], reverse=True)
        if not ranked or ranked[0][0] < min_similarity:
            return None
        runner_up = ranked[1][0] if len(ranked) > 1 else 0.0
        if ranked[0][0] - runner_up < 0.04:
            return None
        return ranked[0][1]

    def get_canonical_brand_name(self, brand_candidate: Optional[str]) -> Optional[str]:
        """
        Nhận vào tên thương hiệu ứng viên (vd: 'AEVA', 'cindy', '22Gram.Official'), nếu thuộc Rentzy
        thì trả về tên chuẩn hóa chính thức của Rentzy (vd: 'AEVA Atelier', 'Cindy C', '22GRAM CLUB').
        """
        if not brand_candidate:
            return None
        norm = normalize_brand_key(brand_candidate)
        if norm in self._exact_map:
            return self._exact_map[norm].get("name")
        if norm in self._alias_map:
            return self._alias_map[norm].get("name")
        matched = self.match_brand(brand_candidate)
        if matched:
            return matched.get("name")
        return None

    def are_brands_compatible(self, brand_a: Optional[str], brand_b: Optional[str]) -> bool:
        """
        Kiểm tra xem hai tên thương hiệu có tương thích / cùng là một thương hiệu hay không.
        Nếu một trong hai bên là None hoặc là nhãn chung chung ('thiết kế may đo', 'chưa rõ', ...) -> Trả về True.
        Nếu cả hai đều là thương hiệu cụ thể khác nhau -> Trả về False.
        """
        if not brand_a or not brand_b:
            return True

        generic_markers = ["chưa", "may đo", "unknown", "không rõ", "tự thiết kế"]
        if any(g in str(brand_a).lower() for g in generic_markers) or any(g in str(brand_b).lower() for g in generic_markers):
            return True

        norm_a = normalize_brand_key(str(brand_a))
        norm_b = normalize_brand_key(str(brand_b))
        if not norm_a or not norm_b:
            return True

        if norm_a == norm_b:
            return True

        # So sánh theo thương hiệu Rentzy chính thức nếu có trong danh bạ
        info_a = self.match_brand(str(brand_a))
        info_b = self.match_brand(str(brand_b))
        if info_a and info_b:
            return info_a.get("id") == info_b.get("id")

        # Kiểm tra chứa nhau (chỉ khi chuỗi con đủ dài >= 4 ký tự)
        if (len(norm_a) >= 4 and norm_a in norm_b) or (len(norm_b) >= 4 and norm_b in norm_a):
            return True

        return False


# Khởi tạo singleton service
rentzy_brand_service = RentzyBrandService()
