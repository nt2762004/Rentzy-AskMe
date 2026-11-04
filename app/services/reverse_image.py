"""
Service for Reverse Image Search using Google Lens (via SerpApi)
Allows Rentzy AI to accurately detect exact brand, designer, dress model name,
and source lookbook articles with 100% visual parity to Google Lens.
"""

import io
import re
import time
import hashlib
import logging
from typing import Any, Dict, List, Optional, Set
from PIL import Image
import httpx
import unicodedata
from urllib.parse import urlparse, unquote

from app.core.config import settings
from app.services.brand_resolution import BrandEvidence, resolve_brand_evidence
from app.services.rentzy_brands import rentzy_brand_service
from app.services.rentzy_urls import extract_rentzy_product_id

logger = logging.getLogger(__name__)

# Sàn phân phối thời trang & Retail Platforms / Multi-brand Marketplaces
RETAILER_MARKETPLACE_BLACKLIST = {
    # Department stores & luxury multi-brand retailers
    "bloomingdale's", "bloomingdales", "bloomingdales.com",
    "nordstrom", "nordstrom.com", "nordstrom rack", "nordstromrack.com",
    "saks", "saks fifth avenue", "saks.com", "saksfifthavenue.com",
    "macy's", "macys", "macys.com",
    "harrods", "harrods.com",
    "selfridges", "selfridges.com",
    "bergdorf goodman", "bergdorfgoodman.com",
    "neiman marcus", "neimanmarcus.com",
    "harvey nichols", "harveynichols.com",
    "lyst", "lyst.com",
    "dillards", "dillard's", "dillards.com",
    "belk", "belk.com",
    "target", "target.com",
    "walmart", "walmart.com",
    "marks & spencer", "marks and spencer", "marksandspencer.com",
    "john lewis", "johnlewis.com",

    # Global multi-brand fashion platforms
    "mean blvd", "meanblvd", "meanblvd.com",
    "revolve", "revolve.com",
    "farfetch", "farfetch.com",
    "ssense", "ssense.com",
    "net-a-porter", "net-a-porter.com",
    "mr porter", "mrporter.com",
    "matchesfashion", "matchesfashion.com",
    "mytheresa", "mytheresa.com",
    "luisaviaroma", "luisaviaroma.com",
    "w concept", "wconcept", "wconcept.com",
    "zalora", "zalora.vn", "zalora.com",
    "yesstyle", "yesstyle.com",
    "asos", "asos.com",
    "glamira", "glamira.vn",

    # Fast fashion & hyper-marketplaces / Boutique US/EU
    "temu", "temu.com",
    "shein", "shein.com", "shein.vn",
    "cider", "shopcider.com",
    "aliexpress", "taobao", "tmall", "1688",
    "fashion nova", "fashionnova", "fashionnova.com",
    "prettylittlething", "prettylittlething.com",
    "princess polly", "princesspolly.com",
    "boohoo", "boohoo.com",
    "missguided", "missguided.co.uk",
    "nasty gal", "nastygal.com",
    "show me your mumu", "showmeyourmumu", "showmeyourmumu.com",
    "inspire uplift", "inspireuplift", "inspireuplift.com",
    "emprada", "emprada.com",
    "peppermayo", "peppermayo.com",
    "innovare denim", "innovaredenim.com",
    "breadaeshon", "breadaeshon.com",
    "editorialist", "editorialist.com",
    "retrofete", "retro fete", "retrofete.com",
    "beach bunny", "beachbunny", "beachbunnyswimwear.com",
    "ego", "egoshoes.com",
    "ella&no", "ella and no", "ellaandno.com",
    "thats so fetch", "thatssofetch.com", "thats so fetch us",
    "soera", "soera.com",

    # Resale & Rental platforms
    "depop", "poshmark", "mercari", "vinted", "grailed", "therealreal", "vestiaire collective",
    "pickle", "shoponpickle", "pickle.com",
    "rent the runway", "renttherunway", "hurr", "by rotation",
    "chợ tốt", "chotot", "chotot.com", "muaban", "muaban.net",

    # E-commerce platforms & CMS
    "shopee", "lazada", "tiki", "sendo",
    "ebay", "etsy", "shopify", "myshopify", "hstatic", "haravan", "woocommerce",
}

# Các nền tảng thời trang thiết kế đa thương hiệu cao cấp (chuyên phân phối đồ thiết kế NTK VN và quốc tế)
# Những sàn này không được dùng làm Brand Name, nhưng TIÊU ĐỀ của chúng chứa thông tin mẫu thiết kế chuẩn
DESIGNER_MARKETPLACE_PLATFORMS = {
    "mean blvd", "meanblvd", "meanblvd.com",
    "revolve", "revolve.com",
    "farfetch", "farfetch.com",
    "ssense", "ssense.com",
    "w concept", "wconcept", "wconcept.com",
}

# Danh sách các cơ quan báo chí, tạp chí tin tức, sàn TMĐT, sàn bán lẻ và mạng xã hội KHÔNG ĐƯỢC coi là thương hiệu thời trang
MEDIA_AND_PLATFORM_BLACKLIST = {
    # Search engines, social networks, video platforms
    "google", "pinterest", "facebook", "instagram", "rentzy",
    "amazon", "tiktok", "youtube", "twitter", "x", "threads", "reddit", "tumblr", "weibo", "xiaohongshu",
    # Báo chí, trang tin tức, thông tấn Việt Nam
    "báo thanh niên", "thanh niên", "thanhnien.vn", "thanhnien",
    "báo tuổi trẻ", "tuổi trẻ", "tuoitre.vn", "tuoitre",
    "vnexpress", "vnexpress.net",
    "dân trí", "báo dân trí", "dantri.com.vn", "dantri",
    "kênh 14", "kenh14", "kenh14.vn",
    "eva", "eva.vn",
    "ngôi sao", "ngoisao", "ngoisao.net", "ngoisao.vnexpress.net",
    "afamily", "afamily.vn",
    "vietnamnet", "vietnamnet.vn",
    "zing", "zing news", "znews", "znews.vn", "zingnews",
    "lao động", "báo lao động", "laodong.vn",
    "tiền phong", "báo tiền phong", "tienphong.vn",
    "phụ nữ", "báo phụ nữ", "phunuonline", "phunuphapluat",
    "24h", "24h.com.vn",
    "soha", "soha.vn",
    "baomoi", "báo mới", "baomoi.com",
    "vtv", "vtv.vn", "vov", "vov.vn",
    "thời báo", "nhân dân", "sài gòn giải phóng",
    "wikipedia", "wiki",
}.union(RETAILER_MARKETPLACE_BLACKLIST)

MEDIA_KEYWORDS = [
    "báo", "tạp chí", "tin tức", "news", "press", "media", "portal", "review",
    "channel", "daily", "express", "online", "thông tấn", "diễn đàn", "forum",
    "truyền hình", "phát thanh", "thời báo", "tin nhanh", "store", "shop", "mall"
]

# Các mẫu câu caption, metadata hành vi mạng xã hội KHÔNG ĐƯỢC làm tên thương hiệu
SOCIAL_METADATA_PATTERNS = [
    r"\badded a new photo\b",
    r"\bđã thêm một ảnh\b",
    r"\bđã thêm \d+\s*(?:ảnh|hình|photo|mục)\b",
    r"\bphotos? by\b",
    r"\btimeline photos?\b",
    r"\bprofile pictures?\b",
    r"\bcover photos?\b",
    r"\bphotos? on facebook\b",
    r"\bon instagram\b",
    r"\bon facebook\b",
    r"\bon pinterest\b",
    r"\bon tiktok\b",
    r"\bview all \d+ comments\b",
    r"\bofficial group\b",
    r"\bcộng đồng\b",
    r"\bhội thanh lý\b",
    r"\bpass đồ\b",
    r"\bthanh lý đồ\b",
]


def is_invalid_brand_name(name: Optional[str]) -> bool:
    """Kiểm tra xem tên có phải là sàn TMĐT, department store, mạng xã hội, tên miền hay caption rác."""
    if not name or not isinstance(name, str):
        return True
    clean = name.strip().lower()
    if len(clean) < 2 or len(clean) > 50:
        return True
    # Không thể là số, mã số, hoặc giá tiền (ví dụ 6.330.000, 199k, 50$)
    if re.search(r"^\d+([.,]\d+)*$", clean) or re.search(r"^\d+\s*(?:k|vnd|đ|\$|usd)", clean):
        return True
    # Từ ngữ danh từ chung tiếng Anh hoặc đại từ hoặc phom dáng cắt may không thể là thương hiệu thời trang
    if clean in {
        "women", "woman", "men", "man", "girl", "lady", "ladies", "dress", "dresses",
        "shirt", "pants", "skirt", "top", "clothes", "clothing", "fashion", "boutique",
        "bubble", "babydoll", "peplum", "smocked", "pleated", "ruched", "tiered", "bodycon", "corset"
    }:
        return True
    if clean in MEDIA_AND_PLATFORM_BLACKLIST:
        return True
    for bl in RETAILER_MARKETPLACE_BLACKLIST:
        if clean == bl or clean.startswith(f"{bl} ") or clean.endswith(f" {bl}"):
            return True
    if any(clean.startswith(prefix) for prefix in ["http://", "https://", "www."]):
        return True
    if any(clean.endswith(ext) for ext in [".vn", ".com", ".net", ".org", ".io", ".co", ".info", ".html"]):
        return True
    if any(re.search(rf"\b{re.escape(kw)}\b", clean) for kw in MEDIA_KEYWORDS):
        return True
    if any(re.search(pat, clean) for pat in SOCIAL_METADATA_PATTERNS):
        return True
    return False


def is_target_platform(link: str, source: str) -> bool:
    """Kiểm tra nguồn có thuộc nền tảng Rentzy, Mạng xã hội thời trang VN hoặc domain .vn."""
    l = (link or "").lower()
    s = (source or "").lower()
    if "rentzy.vn" in l or "rentzy" in s:
        return True
    if any(p in l for p in [".vn/", ".com.vn", ".vn?", ".vn#"]) or l.endswith(".vn"):
        return True
    if any(p in l or p in s for p in ["instagram.com", "facebook.com", "tiktok.com", "threads.net"]):
        return True
    return False


def extract_brand_from_domain_or_link(link: str) -> Optional[str]:
    """Trích xuất tên thương hiệu tự động từ domain chính hãng hoặc tài khoản mạng xã hội."""
    if not link or not isinstance(link, str):
        return None
    try:
        parsed = urlparse(link)
        netloc = parsed.netloc.lower()
        path = parsed.path.strip("/")

        # 1. Mạng xã hội thời trang Lookbook: Facebook, Instagram, Threads, TikTok handle
        if any(sm in netloc for sm in ["facebook.com", "instagram.com", "threads.net", "tiktok.com"]):
            raw_parts = [p for p in path.split("/") if p]
            social_sys_slugs = {
                "p", "reel", "reels", "stories", "tv", "explore", "share",
                "groups", "watch", "marketplace", "events", "photo", "photos",
                "media", "permalink", "hashtag", "pages", "post", "posts"
            }
            if raw_parts and raw_parts[0].lower() not in social_sys_slugs:
                handle = raw_parts[0]
                # Bỏ qua ID số thuần túy (vd /100066527204080/photos/)
                if handle.isdigit():
                    return None
                # Chuẩn hóa tiền tố DesignbyXYZ / MadebyXYZ -> Design by XYZ
                m_pre = re.match(r"^(design|made|created)\s*by\s*(.+)$", handle, re.IGNORECASE)
                if m_pre:
                    handle = f"{m_pre.group(1).title()} by {m_pre.group(2).strip()}"
                if 3 <= len(handle) <= 35 and not is_invalid_brand_name(handle):
                    matched_rentzy = rentzy_brand_service.match_brand(handle)
                    if matched_rentzy:
                        return matched_rentzy["name"]
                    return handle

        # 2. Domain chính hãng (ví dụ benni.us, aevaatelier.vn, leistudio.vn, laviergeofficial.com)
        domain_parts = netloc.split(".")
        if len(domain_parts) >= 2:
            base_name = domain_parts[-2] if domain_parts[-1] in ["com", "vn", "us", "co", "io", "net", "org"] else domain_parts[0]
            if base_name in ["com", "www"] and len(domain_parts) >= 3:
                base_name = domain_parts[-3]
            
            # Làm sạch các hậu tố định danh website phổ biến
            base_clean = re.sub(r"(official|store|boutique|studio|vietnam|vn|shop|online)$", "", base_name, flags=re.IGNORECASE).strip()
            candidates = [base_clean, base_name] if base_clean and base_clean != base_name else [base_name]

            for cand in candidates:
                if 3 <= len(cand) <= 25 and not is_invalid_brand_name(cand):
                    if cand not in ["shopify", "myshopify", "hstatic", "haravan", "wordpress", "wixsite", "cdn"]:
                        matched_rentzy = rentzy_brand_service.match_brand(cand)
                        if matched_rentzy:
                            return matched_rentzy["name"]
                        return cand.upper() if len(cand) <= 5 else cand.title()
    except Exception:
        pass
    return None


def extract_brand_from_title(title: str) -> Optional[str]:
    """
    Trích xuất tên thương hiệu hoặc NTK hoàn toàn tự động từ tiêu đề (Dynamic Extraction):
    - Không dùng danh sách tĩnh hardcode.
    - Nhận diện cấu trúc 'by [Brand]', 'Brand: XYZ', 'NTK / Designer [Tên]'.
    - Tách phân đoạn: Phân đoạn chứa danh từ thời trang là Model, phân đoạn độc lập là Brand.
    """
    if not title:
        return None

    # 0. Ưu tiên số 1 tuyệt đối: Đối chiếu với danh mục 371 Thương hiệu đối tác của Rentzy
    matched_rentzy = rentzy_brand_service.match_brand(title)
    if matched_rentzy:
        return matched_rentzy.get("name")

    title_lower = title.lower()

    # Bỏ qua ngay nếu toàn bộ tiêu đề là thông báo trạng thái mạng xã hội
    if any(re.search(pat, title_lower) for pat in SOCIAL_METADATA_PATTERNS):
        return None

    # 1. Kiểm tra cấu trúc 'by [Brand]' (ví dụ: 'Matilda Corset by AEVA Atelier on MEAN BLVD')
    m_by = re.search(r"\bby\s+([A-Za-zÀ-ỹ0-9\s'\.!]+?)(?:\s+(?:on|at)\b|[-–|•,:]|$)", title, re.IGNORECASE)
    if m_by:
        cand = m_by.group(1).strip()
        if not is_invalid_brand_name(cand) and 1 <= len(cand.split()) <= 4:
            if not any(fn in cand.lower() for fn in FASHION_MODEL_NOUNS):
                return cand.strip()

    # 1.5. Kiểm tra cấu trúc 'Design by [Brand]' / 'Designed by [Brand]'
    m_dby = re.search(r"\b(?:design|designed|made)\s*by\s+([A-Za-zÀ-ỹ0-9\s'\.!]+?)(?:\s*[-–|•,:]|\s+on|\s+at|$)", title, re.IGNORECASE)
    if m_dby:
        cand = m_dby.group(1).strip()
        if not is_invalid_brand_name(cand) and 1 <= len(cand.split()) <= 4:
            if not any(fn in cand.lower() for fn in FASHION_MODEL_NOUNS):
                return f"Design by {cand}"

    # 2. Kiểm tra cấu trúc 'Brand: XYZ' hoặc 'Thương hiệu: XYZ'
    m_brand = re.search(
        r"(?:brand|thương hiệu|nhãn hiệu)\s*[:\-]\s*([A-Za-zÀ-Ỹa-zà-ỹ0-9\s'\.!]+?)(?:\s*(?:giá|price|mã|code|[-–|•,]|$))",
        title,
        re.IGNORECASE,
    )
    if m_brand:
        cand = m_brand.group(1).strip()
        if not is_invalid_brand_name(cand) and 1 <= len(cand.split()) <= 4:
            if not any(fn in cand.lower() for fn in FASHION_MODEL_NOUNS):
                return cand.strip()

    # 3. Kiểm tra cấu trúc 'NTK / Nhà thiết kế / Designer [Tên]'
    m_ntk = re.search(
        r"(?:ntk|nhà thiết kế|designer)\s+([A-ZÀ-Ỹa-zà-ỹ\s]+?)(?:\s*[-–|,.]|\s+với|\s+ra mắt|\s+trình làng|\s+trong|\s+gợi ý|\s+cho|$)",
        title,
        re.IGNORECASE,
    )
    if m_ntk:
        cand = m_ntk.group(1).strip()
        if not is_invalid_brand_name(cand) and len(cand.split()) in [2, 3, 4]:
            return cand.strip()

    # 4. Phân tích các phân đoạn ngăn cách bởi [-–|•:]
    parts = [p.strip() for p in re.split(r"[-–|•:]", title) if p.strip()]
    if len(parts) >= 2:
        for part in parts:
            clean = re.sub(r"^[^\w\s]+|[^\w\s]+$", "", part).strip()
            # Bỏ các từ định danh lookbook/bộ sưu tập ở cuối nếu có
            clean_brand = re.sub(
                r"\b(official\s+lookbook|official\s+store|lookbook|store|boutique|collection|bst|ss\d+|fw\d+)\b",
                "",
                clean,
                flags=re.IGNORECASE,
            ).strip()

            # Chuẩn hóa tiền tố dính liền phổ biến ở các Fanpage Studio thời trang (DesignbyXYZ -> Design by XYZ)
            m_pre = re.match(r"^(design|made|created)\s*by\s*(.+)$", clean_brand, re.IGNORECASE)
            if m_pre:
                clean_brand = f"{m_pre.group(1).title()} by {m_pre.group(2).strip()}"

            if 2 <= len(clean_brand) <= 35 and 1 <= len(clean_brand.split()) <= 4:
                clean_lower = clean_brand.lower()
                # Phân đoạn thương hiệu KHÔNG ĐƯỢC chứa danh từ thời trang
                if not any(fn in clean_lower for fn in FASHION_MODEL_NOUNS):
                    if not is_invalid_brand_name(clean_brand):
                        return clean_brand

    # 5. Phân tích cụm [Brand Prefix] đứng trước danh từ trang phục (nếu không có dấu phân cách rõ ràng)
    if len(parts) < 2:
        words = title.strip().split()
        for idx, w in enumerate(words):
            w_lower = w.lower()
            if any(fn in w_lower for fn in FASHION_MODEL_NOUNS):
                if 1 <= idx <= 3:
                    prefix = " ".join(words[:idx]).strip()
                    if not is_invalid_brand_name(prefix) and not any(fn in prefix.lower() for fn in FASHION_MODEL_NOUNS):
                        return prefix
                break

    return None


# Danh sách các cụm từ tiếp thị, quảng cáo, giật tít mạng xã hội KHÔNG ĐƯỢC làm tên mẫu thiết kế
MARKETING_HEADLINE_BLACKLIST = [
    "hàng mới về", "hang moi ve",
    "thuê đầm", "thue dam", "thuê váy", "thue vay", "thuê áo dài", "thue ao dai",
    "tại rentzy", "tai rentzy", "cập bến rentzy", "cap ben rentzy",
    "chính thức cập bến", "chinh thuc cap ben",
    "new arrival", "new arrivals", "new in", "just in",
    "giá hãng", "gia hang", "giá thuê", "gia thue",
    "thanh lý", "thanh ly", "sale", "giảm giá",
    "added a new photo", "đã thêm một ảnh", "đã thêm 1 ảnh",
    "lookbook", "bộ sưu tập", "bo suu tap", "collection",
    "sunlit elegance", "summer breeze", "soft as",
    "review", "unboxing", "sneak peek", "vibes",
    "on instagram", "trên instagram", "facebook", "tiktok", "pinterest",
    "brand:", "thương hiệu:", "giá:", "price:",
    "hot trend", "outfit of the day", "ootd", "outfit",
    "photos by", "weekends dresses",
    "chính hãng", "cao cấp", "thiết kế cao cấp",
]

# Các danh từ và thuật ngữ định danh mẫu thời trang, phom dáng & kỹ thuật may cắt
FASHION_MODEL_NOUNS = [
    # Danh từ trang phục tiếng Anh & tiếng Việt
    "dress", "set", "gown", "corset", "skirt", "cloak", "cape", "midi", "maxi",
    "mini dress", "maxi dress", "midi dress", "slip dress", "draped dress",
    "đầm", "váy", "set đồ", "áo dài", "suit", "blazer", "chân váy", "áo corset",

    # Phom dáng, cấu trúc & đường cắt may (Silhouette & Cuts)
    "bubble", "bubble hem", "bubble skirt", "bubble dress", "đầm bí", "váy bí",
    "peplum", "smocked", "pleated", "ruched", "tiered", "babydoll", "bodycon",
    "backless", "backless dress", "cutout", "cut-out", "halter", "halter neck",
    "tube", "tube top", "strapless", "off-shoulder", "off shoulder", "trễ vai",
    "áo cổ v", "áo kiểu", "áo croptop", "croptop", "chân váy ngắn", "chân váy dài",
    "xếp tầng", "hở lưng", "cổ yếm", "cúp ngực", "tay bồng", "xẻ tà",
]


def normalize_fashion_text(text: Optional[str]) -> str:
    """Chuẩn hóa văn bản: Phân giải font in đậm Unicode toán học về ASCII và hợp nhất tiếng Việt về NFC."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(text))
    return unicodedata.normalize("NFC", decomposed).strip()


def extract_social_brand_handle(text: Optional[str]) -> Optional[str]:
    """Extract an explicit @handle as an unverified brand hint."""
    if not text:
        return None
    match = re.search(r"(?<![\w.])@([A-Za-z0-9][A-Za-z0-9._-]{2,34})", str(text))
    if not match:
        return None
    handle = match.group(1).strip("._-")
    if not handle or is_invalid_brand_name(handle):
        return None
    partner = rentzy_brand_service.match_brand_candidate(handle)
    return partner.get("name") if partner else handle


def is_invalid_model_name(name: Optional[str]) -> bool:
    """Kiểm tra xem tên mẫu có bị dính cụm từ tiếp thị, giật tít, rác mạng xã hội hay không."""
    if not name or not isinstance(name, str):
        return True
    clean = normalize_fashion_text(name).lower()
    if len(clean) < 3 or len(clean) > 65:
        return True
    if any(m in clean for m in MARKETING_HEADLINE_BLACKLIST):
        return True
    if is_invalid_brand_name(clean):
        return True
    # Không thể là danh từ thời trang chung chung đi kèm với giá tiền/mã số (ví dụ: 'Chân váy dài 799', 'Đầm 199k')
    if re.search(r"\b\d{2,}\s*(?:k|vnd|đ)?\b", clean):
        without_num = re.sub(r"\b\d+\s*(?:k|vnd|đ)?\b", "", clean).strip()
        if without_num in [fn.lower() for fn in FASHION_MODEL_NOUNS] or without_num in ["chân váy dài", "chân váy ngắn", "đầm xòe", "áo vest"]:
            return True
    # Tên mẫu không thể chỉ là danh từ chủng loại trang phục chung chung đơn lẻ thiếu tên định danh
    if clean in {
        "chân váy", "chan vay", "chân váy dài", "chân váy ngắn", "đầm", "dam", "váy", "vay",
        "áo", "ao", "áo vest", "ao vest", "set đồ", "set do", "bộ vest", "bo vest", "bộ đồ",
        "dress", "skirt", "suit", "blazer", "set", "top", "pants", "clothes", "clothing"
    }:
        return True
    # Tên chỉ chứa từ định danh studio/nhà mốt mà không có danh từ thời trang thì không phải tên mẫu
    if any(w in clean for w in ["atelier", "studio", "house of", "couture", "boutique", "official"]) and not any(fn in clean for fn in FASHION_MODEL_NOUNS):
        return True
    return False


def extract_model_from_url(link: str) -> Optional[str]:
    """Trích xuất tên mẫu thiết kế thời trang từ đường dẫn URL (slug)."""
    if not link or not isinstance(link, str):
        return None
    try:
        path = unquote(urlparse(link).path)
        segments = [s for s in path.split("/") if s and not s.isdigit() and len(s) > 2]
        for seg in reversed(segments):
            seg_norm = unicodedata.normalize("NFKD", seg).replace("-", " ").replace("_", " ").strip()
            seg_lower = seg_norm.lower()
            if any(fn in seg_lower for fn in FASHION_MODEL_NOUNS):
                clean_seg = re.sub(
                    r"\b(products|posts|photo|photos|view|item|collections|vi|en)\b",
                    "",
                    seg_norm,
                    flags=re.IGNORECASE,
                ).strip()
                clean_seg = re.split(r"\b(with|a graceful|by)\b", clean_seg, flags=re.IGNORECASE)[0].strip()
                clean_seg = re.sub(r"^(?:women['’]?s?|men['’]?s?|lady['’]?s?|girl['’]?s?|unisex)\s+", "", clean_seg, flags=re.IGNORECASE).strip()
                clean_seg = re.sub(r"^['’\"–\-•\s]+|['’\"–\-•\s]+$", "", clean_seg).strip()
                if not is_invalid_model_name(clean_seg) and 1 <= len(clean_seg.split()) <= 6:
                    return clean_seg.title()
    except Exception:
        pass
    return None


def extract_model_from_title(title: str, brand: Optional[str] = None) -> Optional[str]:
    """Trích xuất tên mẫu sản phẩm cụ thể từ tiêu đề, loại bỏ thương hiệu và giật tít tiếp thị."""
    if not title:
        return None

    title_norm = normalize_fashion_text(title)
    # Loại bỏ tiền tố giới tính / sở hữu cách ở đầu tiêu đề (women's, men's, lady's...)
    title_norm = re.sub(r"^(?:women['’]?s?|men['’]?s?|lady['’]?s?|girl['’]?s?|unisex)\s+", "", title_norm, flags=re.IGNORECASE).strip()
    title_norm = re.sub(r"^['’\"–\-•\s]+", "", title_norm).strip()

    # 1. Tách theo các ký tự phân cách chuẩn (- | – • :)
    parts = re.split(r"[-–|•:]", title_norm)
    for part in parts:
        clean = part.strip()
        clean = re.sub(r"^(?:women['’]?s?|men['’]?s?|lady['’]?s?|girl['’]?s?|unisex)\s+", "", clean, flags=re.IGNORECASE).strip()
        clean = re.sub(r"^['’\"–\-•\s]+|['’\"–\-•\s]+$", "", clean).strip()
        if not clean:
            continue
        if brand and brand.lower() in clean.lower():
            clean = re.sub(re.escape(brand), "", clean, flags=re.IGNORECASE).strip()
            clean = re.sub(r"^['’\"–\-•\s]+|['’\"–\-•\s]+$", "", clean).strip()

        clean_lower = clean.lower()
        if any(fn in clean_lower for fn in FASHION_MODEL_NOUNS):
            # Cắt ngắn nếu có các từ nối miêu tả dài (with, by...)
            clean = re.split(r"\b(with|a graceful|by)\b", clean, flags=re.IGNORECASE)[0].strip()
            # Cắt ngắn nếu có thông tin size hoặc mã màu ở cuối (vd: 'Cream XS/S/M/L...')
            clean = re.split(r"\b(?:cream|white|black|red|blue|pink|yellow|xs|s|m|l|xl|xxl)\b(?:\s*[/,]\s*(?:xs|s|m|l|xl|xxl))*", clean, flags=re.IGNORECASE)[0].strip()
            clean = re.sub(r"^['’\"–\-•\s]+|['’\"–\-•\s]+$", "", clean).strip()
            if not is_invalid_model_name(clean) and 3 <= len(clean) <= 50:
                formatted = clean if any(c.isupper() for c in clean) else clean.title()
                return formatted

    # 2. Tìm kiếm pattern cụ thể có chứa danh từ thời trang
    m_pattern = re.search(
        r"\b([A-ZÀ-Ỹa-zà-ỹ0-9'\s&]{2,30}\s+(?:Dress|Set|Gown|Corset|Skirt|Cloak|Cape|Midi|Maxi|Đầm|Váy|Set đồ|Áo dài))\b",
        title_norm,
        re.IGNORECASE,
    )
    if m_pattern:
        cand = m_pattern.group(1).strip()
        cand = re.sub(r"^(?:women['’]?s?|men['’]?s?|lady['’]?s?|girl['’]?s?|unisex)\s+", "", cand, flags=re.IGNORECASE).strip()
        cand = re.sub(r"^['’\"–\-•\s]+|['’\"–\-•\s]+$", "", cand).strip()
        if brand and brand.lower() in cand.lower():
            cand = re.sub(re.escape(brand), "", cand, flags=re.IGNORECASE).strip()
            cand = re.sub(r"^['’\"–\-•\s]+|['’\"–\-•\s]+$", "", cand).strip()
        if not is_invalid_model_name(cand) and 3 <= len(cand) <= 50:
            formatted = cand if any(c.isupper() for c in cand) else cand.title()
            return formatted

    return None


def score_visual_match(item: Dict[str, Any]) -> float:
    """
    Chấm điểm độ ưu tiên nguồn cho từng kết quả so khớp Google Lens:
    - Nguồn từ Rentzy (rentzy.vn): +150 điểm
    - Khớp với Thương hiệu đối tác chính thức của Rentzy: +100 điểm
    - Tên miền Việt Nam (.vn, .com.vn): +80 điểm
    - Mạng xã hội Lookbook thời trang (Instagram, Facebook, TikTok, Threads): +50 điểm
    - Có thông tin giá bán sản phẩm chính hãng (Price Signal): +30 điểm
    - Trang Lookbook / BST / Atelier thời trang chính hãng: +20 điểm
    - Sàn bán lẻ/TMĐT nước ngoài hoặc nguồn không thuộc Target Platform: -100 điểm
    """
    link = (item.get("link") or "").lower()
    source = (item.get("source") or "").lower()
    raw_title = item.get("title") or ""
    title = raw_title.lower()

    score = 0.0

    # 1. Nguồn Rentzy (rentzy.vn, thanhly.rentzy.vn) - Tiên quyết số 1 tuyệt đối của hệ thống Chatbot Rentzy
    if is_rentzy_url(link) or source.strip() == "rentzy":
        # Mọi kết quả tìm thấy trực tiếp trên hệ sinh thái Rentzy đều được ưu tiên tối đa
        if any(p in link for p in ["/product/", "/san-pham/", "/item/", "/products/"]):
            score += 200.0
        else:
            score += 180.0

    # 2. Khớp trực tiếp thương hiệu đối tác Rentzy
    matched_partner = rentzy_brand_service.match_brand(raw_title) or rentzy_brand_service.match_brand(link) or rentzy_brand_service.match_brand(source)
    if matched_partner:
        score += 80.0
        # BONUS: Nếu tiêu đề chứa cả thương hiệu đối tác VÀ tên mẫu thiết kế/thời trang cụ thể
        cand_model = extract_model_from_title(raw_title, brand=matched_partner.get("name"))
        if cand_model and not is_invalid_model_name(cand_model) and len(cand_model.split()) >= 2:
            score += 40.0

    # 3. Tên miền Việt Nam (.vn) ngoài Rentzy (tránh cộng dồn kép cho rentzy.vn)
    if not is_rentzy_url(link):
        if any(d in link for d in [".vn/", ".com.vn", ".vn?", ".vn#"]) or link.endswith(".vn"):
            score += 80.0

    # 4. Mạng xã hội Lookbook thời trang chính thức (Instagram, Facebook, TikTok, Threads)
    if any(s in link or s in source for s in ["instagram.com", "facebook.com", "tiktok.com", "threads.net"]):
        score += 60.0

    # 5. Có thông tin giá bán sản phẩm chính hãng (Merchant Product Signal)
    if item.get("price"):
        score += 30.0

    # 6. Trang Lookbook / BST / Atelier thời trang chính hãng
    if any(kw in link or kw in title for kw in ["lookbook", "collection", "runway", "atelier", "couture", "bộ sưu tập"]):
        score += 20.0

    netloc = ""
    try:
        netloc = urlparse(link).netloc.lower()
    except Exception:
        pass

    # 6.5. Nền tảng thời trang thiết kế đa thương hiệu (Mean BLVD, Revolve, Farfetch...)
    is_designer_platform = any(dp in source or dp in netloc for dp in DESIGNER_MARKETPLACE_PLATFORMS)
    if is_designer_platform:
        score += 60.0

    # 7. Phạt điểm sàn bán lẻ / marketplace / báo chí nằm trong blacklist (ngoại trừ rentzy)

    is_blacklisted = False
    for bl in MEDIA_AND_PLATFORM_BLACKLIST:
        if bl == "rentzy":
            continue
        if source == bl or source.startswith(bl + " ") or source.endswith(" " + bl):
            is_blacklisted = True
            break
        if bl in netloc and (len(bl) >= 4 or bl in netloc.split(".")):
            is_blacklisted = True
            break

    if is_blacklisted:
        if matched_partner:
            score -= 20.0  # Sàn bán lẻ đa thương hiệu đang bán hàng đối tác Rentzy -> chỉ trừ nhẹ
        elif is_designer_platform:
            score -= 10.0  # Sàn thiết kế uy tín -> trừ nhẹ để nhường vị trí #1 cho Rentzy/.vn nhưng giữ nguyên Model Name
        else:
            score -= 150.0

    return score


def rerank_visual_matches(visual_matches: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sắp xếp lại các kết quả Google Lens theo thứ tự ưu tiên thị trường Rentzy & Việt Nam."""
    if not visual_matches:
        return []
    return sorted(visual_matches, key=score_visual_match, reverse=True)


def is_rentzy_url(url: Optional[str]) -> bool:
    """Return True only for the Rentzy apex domain or a real subdomain."""
    if not url:
        return False
    try:
        hostname = (urlparse(url).hostname or "").lower().rstrip(".")
    except Exception:
        return False
    return hostname == "rentzy.vn" or hostname.endswith(".rentzy.vn")


def is_rentzy_product_url(url: Optional[str]) -> bool:
    if not is_rentzy_url(url):
        return False
    try:
        path = (urlparse(url or "").path or "").lower()
    except Exception:
        return False
    return any(segment in path for segment in ("/product/", "/products/", "/san-pham/", "/item/"))


def build_lens_search_variants(base_params: Dict[str, Any]) -> List[tuple[str, Dict[str, Any]]]:
    """Build the ordered, localized Lens queries used for every image."""
    localized = {
        **base_params,
        "hl": settings.LENS_LANGUAGE,
        "country": settings.LENS_COUNTRY,
        "type": "visual_matches",
        "safe": "active",
        "auto_crop": "false",
    }
    return [
        ("rentzy_first", {**localized, "q": settings.LENS_RENTZY_QUERY}),
        ("general_vn", localized),
    ]


class GoogleLensReverseSearchService:
    """Service tìm kiếm ngược bằng hình ảnh qua Google Lens Engine (SerpApi)."""

    def __init__(self, timeout: float = 25.0):
        self.timeout = timeout
        self.upload_url = "https://serpapi.com/image"
        self.search_url = "https://serpapi.com/search"
        # In-memory cache lưu kết quả theo image hash (TTL: 2 giờ)
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._cache_ttl = 7200
        # Multi-Key Rotation Pool
        self._current_key_idx: int = 0
        self._exhausted_keys: Set[str] = set()

    def _get_api_keys(self) -> List[str]:
        """Lấy danh sách các API key từ cấu hình settings.SERPAPI_KEY (hỗ trợ phân tách dấu phẩy)."""
        raw_keys = getattr(settings, "SERPAPI_KEY", "") or ""
        if not raw_keys:
            return []
        keys = [k.strip() for k in str(raw_keys).split(",") if k.strip()]
        return keys

    def _is_quota_exhausted_error(self, status_code: int, response_text: str, json_data: Optional[Dict[str, Any]] = None) -> bool:
        """Kiểm tra phản hồi có phải là lỗi hết quota hoặc bị rate limit không."""
        if status_code == 429:
            return True
        
        err_msg = ""
        if json_data and isinstance(json_data, dict):
            err_msg = str(json_data.get("error", "")).lower()
        if not err_msg and response_text:
            err_msg = response_text.lower()

        exhaustion_indicators = [
            "run out of searches",
            "search limit reached",
            "monthly search limit",
            "your account has run out",
            "quota exceeded",
            "rate limit",
            "invalid api key",
            "forbidden",
            "unauthorized"
        ]
        return any(ind in err_msg for ind in exhaustion_indicators)

    def _get_image_hash(self, image_bytes: bytes) -> str:
        return hashlib.sha256(image_bytes).hexdigest()

    def _prepare_image_for_upload(
        self,
        image_bytes: bytes,
        max_bytes: int = 480 * 1024,
        max_dimension: int = 1600,
        max_kb: Optional[int] = None,
    ) -> bytes:
        """
        Chuẩn hóa dung lượng ảnh đảm bảo TUYỆT ĐỐI KHÔNG vượt quá giới hạn cứng 500KB của SerpApi.
        NGUYÊN TẮC BẤT DI BẤT DỊCH:
        1. TUYỆT ĐỐI KHÔNG CROP (không cắt/xén ảnh) để giữ nguyên vẹn 100% bố cục, chi tiết váy và phụ kiện.
        2. Nếu dung lượng gốc <= max_bytes (480KB) và kích thước <= max_dimension: giữ nguyên bytes gốc.
        3. Nếu vượt quá, co tỷ lệ đồng dạng (uniform rescale) giữ nguyên aspect ratio w/h, kết hợp nén
           thích ứng JPEG (adaptive step-down quality) đến khi đạt <= max_bytes (thường trong khoảng 300KB - 480KB).
        """
        # Backward compatibility for callers that used the former kilobyte-based
        # limit. Keep one canonical byte limit internally.
        if max_kb is not None:
            max_bytes = max(1, int(max_kb)) * 1024

        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                w, h = img.size
                if len(image_bytes) <= max_bytes and max(w, h) <= max_dimension:
                    logger.info("  ├── [GoogleLens:ImagePrep] Ảnh gốc đã đạt chuẩn (Size: %.1f KB, Dim: %dx%d, No-crop)", len(image_bytes) / 1024, w, h)
                    return image_bytes

                if img.mode in ("RGBA", "P"):
                    img = img.convert("RGB")

                cur_w, cur_h = w, h
                # Co tỷ lệ đồng dạng nếu kích thước lớn hơn 1600px (giữ nguyên aspect ratio w/h, KHÔNG CROP)
                if max(cur_w, cur_h) > max_dimension:
                    scale = max_dimension / max(cur_w, cur_h)
                    cur_w = max(1, int(round(cur_w * scale)))
                    cur_h = max(1, int(round(cur_h * scale)))
                    img = img.resize((cur_w, cur_h), Image.Resampling.LANCZOS)

                # Vòng lặp nén thích ứng chất lượng ảnh JPEG (step-down quality) không làm mất pixel
                quality_steps = [92, 86, 80, 75, 70, 65, 55, 45]
                for q in quality_steps:
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=q, optimize=True)
                    out_bytes = buf.getvalue()
                    if len(out_bytes) <= max_bytes:
                        logger.info(
                            "  ├── [GoogleLens:ImagePrep] Đã nén thích ứng không crop: %.1f KB -> %.1f KB (Quality: %d, Dim: %dx%d)",
                            len(image_bytes) / 1024, len(out_bytes) / 1024, q, cur_w, cur_h
                        )
                        return out_bytes

                # Trường hợp ảnh hoa văn cực kỳ dày đặc: tiếp tục co tỷ lệ đồng dạng từng bước 15% (giữ nguyên w/h)
                while max(cur_w, cur_h) > 600:
                    cur_w = int(cur_w * 0.85)
                    cur_h = int(cur_h * 0.85)
                    img = img.resize((cur_w, cur_h), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=70, optimize=True)
                    out_bytes = buf.getvalue()
                    if len(out_bytes) <= max_bytes:
                        logger.info(
                            "  ├── [GoogleLens:ImagePrep] Đã thu nhỏ đồng dạng không crop: %.1f KB -> %.1f KB (Dim: %dx%d)",
                            len(image_bytes) / 1024, len(out_bytes) / 1024, cur_w, cur_h
                        )
                        return out_bytes

                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=65, optimize=True)
                out_bytes = buf.getvalue()
                logger.info(
                    "  ├── [GoogleLens:ImagePrep] Hoàn tất chuẩn hóa an toàn không crop: %.1f KB -> %.1f KB (Dim: %dx%d)",
                    len(image_bytes) / 1024, len(out_bytes) / 1024, cur_w, cur_h
                )
                return out_bytes
        except Exception as exc:
            logger.warning("[GoogleLens:Warning] Lỗi chuẩn bị ảnh trước upload: %s", exc)
            return image_bytes

    def search_by_image(self, image_bytes: Optional[bytes] = None, image_url: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        Gửi ảnh lên Google Lens qua SerpApi.
        Hỗ trợ 2 phương thức:
        - image_url: Gửi trực tiếp Public URL của ảnh (nhanh hơn 1 chặng mạng, không bị giới hạn 500KB của SerpApi).
        - image_bytes: Gửi binary bytes (tự động nén thích ứng không crop an toàn < 480KB).
        Hỗ trợ xoay vòng đa key (Multi-Key Rotation Pool):
        - Nếu key hiện tại hết hạn quota (429 hoặc out of searches), tự động chuyển sang key tiếp theo.
        - Nếu toàn bộ key đều cạn kiệt, âm thầm fallback sang Gemini Vision.
        """
        if not image_bytes and not image_url:
            return None

        api_keys = self._get_api_keys()
        if not api_keys:
            logger.info("  ├── [GoogleLens:Info] Chưa cấu hình SERPAPI_KEY trong .env -> Bỏ qua Reverse Search")
            return None

        # Lọc danh sách key còn khả dụng
        available_keys = [k for k in api_keys if k not in self._exhausted_keys]
        if not available_keys:
            logger.warning("  ├── [GoogleLens:Warning] Toàn bộ %d API key đã bị đánh dấu hết quota! Thử reset danh sách...", len(api_keys))
            self._exhausted_keys.clear()
            available_keys = api_keys

        image_identity = image_url.strip() if image_url else self._get_image_hash(image_bytes)
        cache_descriptor = "|".join([
            image_identity,
            str(settings.LENS_CACHE_VERSION),
            str(settings.LENS_COUNTRY),
            str(settings.LENS_LANGUAGE),
            str(settings.LENS_RENTZY_QUERY),
        ])
        img_hash = hashlib.sha256(cache_descriptor.encode("utf-8")).hexdigest()
        now = time.time()
        cached = self._cache.get(img_hash)
        if cached and (now - cached.get("timestamp", 0) < self._cache_ttl):
            logger.info("  ├── [GoogleLens:Cache] Lấy kết quả Google Lens từ Cache cho hash=%s", img_hash[:8])
            return cached.get("data")

        try:
            logger.info("  ├── [GoogleLens:Start] Bắt đầu quét ảnh ngược qua Google Lens Engine (%d keys cấu hình)...", len(api_keys))
            prepared_bytes = self._prepare_image_for_upload(image_bytes) if image_bytes else None

            with httpx.Client(timeout=self.timeout) as client:
                total_avail = len(available_keys)
                start_offset = self._current_key_idx % total_avail
                ordered_keys = available_keys[start_offset:] + available_keys[:start_offset]

                for idx, current_key in enumerate(ordered_keys, 1):
                    masked_key = f"{current_key[:6]}...{current_key[-4:]}" if len(current_key) > 10 else "***"
                    logger.info("  ├── [GoogleLens:Key] Đang dùng Key %d/%d (%s)...", idx, len(ordered_keys), masked_key)

                    search_params = {
                        "engine": "google_lens",
                        "api_key": current_key,
                    }

                    # Cách 1: Sử dụng Direct URL trực tiếp nếu có
                    if image_url:
                        search_params["url"] = image_url.strip()
                    else:
                        # Cách 2: Upload nhị phân an toàn lấy image_id
                        try:
                            upload_resp = client.post(
                                self.upload_url,
                                files={"image": ("dress.jpg", prepared_bytes, "image/jpeg")},
                                data={"api_key": current_key},
                            )
                        except Exception as upload_err:
                            logger.warning("  ├── [GoogleLens:NetworkError] Lỗi kết nối khi upload ảnh: %s", upload_err)
                            continue

                        upload_json = None
                        try:
                            upload_json = upload_resp.json()
                        except Exception:
                            pass

                        if upload_resp.status_code != 200 or not upload_json or not upload_json.get("image_id"):
                            if self._is_quota_exhausted_error(upload_resp.status_code, upload_resp.text, upload_json):
                                logger.warning(
                                    "  ├── [GoogleLens:KeyExhausted] Key %s đã hết lượt tìm kiếm (HTTP %d). Tự động xoay vòng sang key tiếp theo!",
                                    masked_key,
                                    upload_resp.status_code
                                )
                                self._exhausted_keys.add(current_key)
                                continue
                            else:
                                logger.warning(
                                    "  └── [GoogleLens:Warning] Upload ảnh thất bại HTTP %d (Size: %.1f KB): %s",
                                    upload_resp.status_code,
                                    len(prepared_bytes) / 1024 if prepared_bytes else 0,
                                    upload_resp.text[:150]
                                )
                                continue

                        search_params["image_id"] = upload_json.get("image_id")
                    key_exhausted = False
                    last_result: Optional[Dict[str, Any]] = None
                    variants = build_lens_search_variants(search_params)

                    for query_mode, variant_params in variants:
                        logger.info(
                            "  ├── [GoogleLens:Query] mode=%s country=%s hl=%s q=%s",
                            query_mode,
                            settings.LENS_COUNTRY,
                            settings.LENS_LANGUAGE,
                            variant_params.get("q") or "[none]",
                        )
                        try:
                            search_resp = client.get(self.search_url, params=variant_params)
                        except Exception as search_err:
                            logger.warning("  ├── [GoogleLens:NetworkError] Lỗi kết nối khi query Lens (%s): %s", query_mode, search_err)
                            continue

                        search_json = None
                        try:
                            search_json = search_resp.json()
                        except Exception:
                            pass

                        if search_resp.status_code != 200:
                            if self._is_quota_exhausted_error(search_resp.status_code, search_resp.text, search_json):
                                logger.warning(
                                    "  ├── [GoogleLens:KeyExhausted] Key %s hết quota khi query Lens (HTTP %d). Đổi sang key khác...",
                                    masked_key,
                                    search_resp.status_code,
                                )
                                self._exhausted_keys.add(current_key)
                                key_exhausted = True
                                break
                            logger.warning(
                                "  ├── [GoogleLens:Warning] Query Lens mode=%s thất bại HTTP %d: %s",
                                query_mode,
                                search_resp.status_code,
                                search_resp.text[:120],
                            )
                            continue

                        try:
                            self._current_key_idx = api_keys.index(current_key)
                        except ValueError:
                            self._current_key_idx = 0

                        parsed_result = self._parse_lens_results(search_json or {}, query_mode=query_mode)
                        last_result = parsed_result

                        # First-party evidence is authoritative. Only fall back to
                        # the general Vietnamese Lens query when Rentzy did not
                        # yield a confidently resolved brand.
                        if query_mode == "rentzy_first" and not (
                            parsed_result.get("brand") and parsed_result.get("is_in_rentzy")
                        ):
                            logger.info("  ├── [GoogleLens:RentzyFirst] Chưa có bằng chứng Rentzy đủ mạnh -> mở rộng tìm kiếm Việt Nam")
                            continue

                        self._cache[img_hash] = {"data": parsed_result, "timestamp": now}
                        logger.info(
                            "  └── [GoogleLens:Done] mode=%s Brand='%s' Confidence=%.2f Model='%s' Matches=%d",
                            query_mode,
                            parsed_result.get("brand"),
                            float(parsed_result.get("brand_confidence") or 0.0),
                            parsed_result.get("model_name"),
                            len(parsed_result.get("articles", [])),
                        )
                        return parsed_result

                    if key_exhausted:
                        continue
                    if last_result is not None:
                        self._cache[img_hash] = {"data": last_result, "timestamp": now}
                        return last_result

            logger.warning("  └── [GoogleLens:Fallback] Đã thử qua tất cả các Key khả dụng nhưng không thành công -> Fallback sang Gemini Vision.")
            return None

        except Exception as exc:
            logger.warning("  └── [GoogleLens:Error] Lỗi khi tra cứu Google Lens: %s", exc)
            return None

    def _parse_lens_results(self, data: Dict[str, Any], query_mode: str = "general_vn") -> Dict[str, Any]:
        """Trích xuất thương hiệu, tên sản phẩm và danh sách link từ phản hồi SerpApi Google Lens."""
        raw_visual_matches = data.get("visual_matches", [])
        if query_mode == "rentzy_first":
            raw_visual_matches = [
                item for item in raw_visual_matches
                if is_rentzy_url(item.get("link"))
            ]
        knowledge_graph = data.get("knowledge_graph", [])

        # Đánh dấu vị trí thị giác gốc chính xác từ Google Lens (1-based index)
        for pos, item in enumerate(raw_visual_matches, 1):
            item["_raw_pos"] = pos

        # Lọc chặt: Loại bỏ hoàn toàn nguồn từ sàn bán lẻ / department store bị blacklist
        target_matches = []
        for item in raw_visual_matches:
            l = (item.get("link") or "").lower()
            s = (item.get("source") or "").lower()
            t = item.get("title") or ""

            # Kiểm tra xem có bị dính blacklist sàn bán lẻ không (ngoại trừ rentzy)
            netloc = ""
            try:
                netloc = urlparse(l).netloc.lower()
            except Exception:
                pass

            is_bl = False
            for bl in MEDIA_AND_PLATFORM_BLACKLIST:
                if bl == "rentzy":
                    continue
                if s == bl or s.startswith(bl + " ") or s.endswith(" " + bl):
                    is_bl = True
                    break
                if bl in netloc and (len(bl) >= 4 or bl in netloc.split(".")):
                    is_bl = True
                    break

            is_designer_platform = any(dp in s or dp in netloc for dp in DESIGNER_MARKETPLACE_PLATFORMS)

            if is_bl and not is_designer_platform:
                if rentzy_brand_service.match_brand(t) or rentzy_brand_service.match_brand(l):
                    target_matches.append(item)
                continue

            if (
                is_target_platform(l, s)
                or is_designer_platform
                or rentzy_brand_service.match_brand(t)
                or rentzy_brand_service.match_brand(l)
                or rentzy_brand_service.match_brand(s)
            ):
                target_matches.append(item)

        # Nếu có kết quả thuộc target platform, chỉ dùng target_matches để loại bỏ hoàn toàn nhiễu từ các shop bán lẻ nước ngoài
        use_matches = target_matches if target_matches else [
            m for m in raw_visual_matches
            if not any(
                bl in (m.get("source") or "").lower() or bl in (m.get("link") or "").lower()
                for bl in RETAILER_MARKETPLACE_BLACKLIST
                if bl != "rentzy" and bl not in DESIGNER_MARKETPLACE_PLATFORMS
            )
        ]

        # Áp dụng Hybrid Re-ranking: Đẩy Rentzy, web .vn và mạng xã hội Lookbook lên đầu
        visual_matches = rerank_visual_matches(use_matches)

        brand = None
        model_name = None
        is_in_rentzy = False
        rentzy_brand_info = None
        articles: List[Dict[str, str]] = []
        top_matches: List[Dict[str, str]] = []
        rentzy_product_ids: List[int] = []

        # Thu thập danh sách tiêu đề khớp từ Google Lens sau khi đã Re-rank
        raw_titles = [item.get("title", "").strip() for item in visual_matches if item.get("title")]

        # Thu thập các ứng viên thương hiệu theo cơ chế biểu quyết đồng thuận (Consensus Voting)
        brand_candidates: Dict[str, Dict[str, Any]] = {}
        brand_evidence: List[BrandEvidence] = []

        def add_brand_candidate(
            name: Optional[str],
            weight: float,
            source_id: Optional[str] = None,
            has_product: bool = False,
            evidence_kind: str = "title",
            visual_rank: int = 1,
        ):
            if not name or is_invalid_brand_name(name):
                return
            clean_name = name.strip()
            clean_name = re.sub(r"^[@#]+", "", clean_name).strip()

            # Chuẩn hóa tiền tố dính liền phổ biến: DesignbyXYZ -> Design by XYZ
            m_pre = re.match(r"^(design|made|created)\s*by\s*(.+)$", clean_name, re.IGNORECASE)
            if m_pre:
                clean_name = f"{m_pre.group(1).title()} by {m_pre.group(2).strip()}"

            if clean_name.lower() in [fn.lower() for fn in FASHION_MODEL_NOUNS]:
                return

            # Đối chiếu với danh bạ 371 thương hiệu Rentzy
            is_partner = False
            matched_rentzy = rentzy_brand_service.match_brand(clean_name)
            if matched_rentzy:
                clean_name = matched_rentzy.get("name") or clean_name
                is_partner = True
            elif rentzy_brand_service.is_partner_brand(clean_name):
                canonical = rentzy_brand_service.get_canonical_brand_name(clean_name)
                clean_name = canonical or clean_name
                is_partner = True

            key = clean_name.lower()
            src_key = source_id or f"anon_{len(brand_candidates)}"

            if key not in brand_candidates:
                brand_candidates[key] = {
                    "raw_score": weight,
                    "sources": {src_key},
                    "display_name": clean_name,
                    "is_partner": is_partner,
                    "has_product_link": has_product,
                }
            else:
                brand_candidates[key]["raw_score"] += weight
                brand_candidates[key]["sources"].add(src_key)
                if has_product:
                    brand_candidates[key]["has_product_link"] = True
                if is_partner:
                    brand_candidates[key]["is_partner"] = True
                if any(c.isupper() for c in clean_name) and not any(c.isupper() for c in brand_candidates[key]["display_name"]):
                    brand_candidates[key]["display_name"] = clean_name

            brand_evidence.append(
                BrandEvidence(
                    brand=clean_name,
                    source_id=src_key,
                    kind=evidence_kind,
                    visual_rank=visual_rank,
                    is_partner=is_partner,
                )
            )

        # 2. Quét visual_matches đã được Re-rank để thu thập bài viết và biểu quyết thương hiệu
        for item in visual_matches:
            title = item.get("title", "").strip()
            source = item.get("source", "").strip()
            link = item.get("link", "").strip()
            price_info = item.get("price", {})
            price_str = price_info.get("value") if isinstance(price_info, dict) else str(price_info) if price_info else ""

            if not title or not link:
                continue

            direct_product_id = extract_rentzy_product_id(link)
            if direct_product_id and direct_product_id not in rentzy_product_ids:
                rentzy_product_ids.append(direct_product_id)

            priority = score_visual_match(item)
            rank_multiplier = max(0.5, 1.0 + priority / 100.0)

            # Xác định source_id để phân biệt nguồn độc lập (theo hostname domain hoặc tên source)
            source_id = source or ""
            try:
                if link:
                    domain = urlparse(link).netloc.lower()
                    source_id = domain or source
            except Exception:
                pass
            if not source_id:
                source_id = f"item_{len(top_matches)}"

            raw_pos = int(item.get("_raw_pos") or len(top_matches) + 1)
            is_rentzy_source = is_rentzy_url(link) or (source.lower() == "rentzy")
            has_rentzy_prod = is_rentzy_source

            if len(top_matches) < 6:
                top_matches.append({
                    "title": title,
                    "source": source,
                    "link": link,
                    "priority_score": priority,
                })

            # 1. Khớp thương hiệu Rentzy trực tiếp - Tiên quyết số 1 tuyệt đối nếu nguồn từ chính Rentzy
            rentzy_match = rentzy_brand_service.match_brand(title) or rentzy_brand_service.match_brand(link) or rentzy_brand_service.match_brand(source)
            if rentzy_match:
                cand_m = extract_model_from_title(title, brand=rentzy_match["name"])
                model_synergy = 1.3 if (cand_m and not is_invalid_model_name(cand_m) and len(cand_m.split()) >= 2) else 1.0
                rentzy_weight = 120.0 if is_rentzy_source else 25.0
                add_brand_candidate(
                    rentzy_match["name"],
                    rentzy_weight * rank_multiplier * model_synergy,
                    source_id=source_id,
                    has_product=has_rentzy_prod,
                    evidence_kind=(
                        "rentzy_product"
                        if is_rentzy_product_url(link)
                        else "rentzy_page"
                        if is_rentzy_source
                        else "partner_mention"
                    ),
                    visual_rank=raw_pos,
                )

            # 2. Biểu quyết thương hiệu từ tiêu đề (trọng số 4.0 * rank_multiplier)
            b_title = extract_brand_from_title(title)
            if b_title:
                add_brand_candidate(
                    b_title,
                    4.0 * rank_multiplier,
                    source_id=source_id,
                    has_product=has_rentzy_prod,
                    evidence_kind="title",
                    visual_rank=raw_pos,
                )

            # 3. Biểu quyết thương hiệu từ nguồn (trọng số 2.0 * rank_multiplier nếu không phải sàn TMĐT / báo chí)
            if source and not is_invalid_brand_name(source):
                add_brand_candidate(
                    source,
                    2.0 * rank_multiplier,
                    source_id=source_id,
                    has_product=has_rentzy_prod,
                    evidence_kind="source",
                    visual_rank=raw_pos,
                )

            # 4. Biểu quyết thương hiệu từ domain/handle/fanpage chính chủ (trọng số 15.0 * rank_multiplier)
            b_domain = extract_brand_from_domain_or_link(link)
            if b_domain:
                add_brand_candidate(
                    b_domain,
                    15.0 * rank_multiplier,
                    source_id=source_id,
                    has_product=has_rentzy_prod,
                    evidence_kind="domain",
                    visual_rank=raw_pos,
                )

            if len(articles) < 4:
                snippet = f"Nguồn: {source}" + (f" | Giá: {price_str}" if price_str else "")
                articles.append({
                    "title": title,
                    "url": link,
                    "snippet": snippet,
                })

        # Resolve with confidence, ambiguity and independent-source gates.
        brand_decision = resolve_brand_evidence(
            brand_evidence,
            min_confidence=settings.LENS_MIN_BRAND_CONFIDENCE,
            min_margin=settings.LENS_MIN_BRAND_MARGIN,
            min_independent_sources=settings.LENS_MIN_INDEPENDENT_SOURCES,
        )
        if brand_decision.accepted and brand_decision.brand:
            brand = brand_decision.brand
            if rentzy_brand_service.is_partner_brand(brand):
                brand = rentzy_brand_service.get_canonical_brand_name(brand)
                is_in_rentzy = True
                rentzy_brand_info = rentzy_brand_service.match_brand(brand)
        else:
            logger.info(
                "  ├── [GoogleLens:BrandRejected] reason=%s confidence=%.2f runner_up=%.2f sources=%d",
                brand_decision.reason,
                brand_decision.confidence,
                brand_decision.runner_up_confidence,
                brand_decision.independent_sources,
            )

        # An explicit social handle is useful for catalog lookup and for a
        # clearly-labelled unverified hint, but it is not strong enough to pass
        # the confidence gate on its own.
        brand_hint = brand_decision.candidate_brand
        if not brand_hint:
            for match_item in (visual_matches or raw_visual_matches):
                brand_hint = extract_social_brand_handle(match_item.get("title"))
                if brand_hint:
                    break

        # 3. Thuật toán trích xuất TÊN MẪU THIẾT KẾ (Fashion Model Extraction)
        # Sử dụng độ tương đồng hình ảnh thị giác (raw position từ Google Lens) kết hợp tín hiệu trang sản phẩm
        # Ưu tiên các kết quả Top 1-15 của Google Lens và các sàn thời trang thiết kế uy tín
        matches_for_model = visual_matches if visual_matches else raw_visual_matches
        candidates: Dict[str, float] = {}
        for idx, m in enumerate(matches_for_model):
            t = m.get("title", "").strip()
            l = m.get("link", "").strip()
            s = (m.get("source") or "").strip().lower()
            
            # Vị trí gốc trong kết quả thị giác Google Lens
            raw_pos = m.get("_raw_pos", idx + 1)

            # Bỏ qua các kết quả quá xa (từ vị trí 25 trở đi) để tránh nhiễu từ các phụ kiện hoặc đồ tương tự khác
            if raw_pos > 25:
                continue

            # Handles and size labels identify the source/shop, not the garment
            # model. Removing them prevents values such as
            # "Set @Aesthete.Stuu Size" from becoming a model name.
            model_title = re.sub(r"(?<![\w.])@[A-Za-z0-9][A-Za-z0-9._-]{2,34}", " ", t)
            model_title = re.sub(r"\bsize(?:\s*(?:xs|s|m|l|xl|xxl|\d+))?\b", " ", model_title, flags=re.IGNORECASE)
            model_title = re.sub(r"\b\d+\s*(?:tr|triệu|k|nghìn)(?:\s*\d+)?\b", " ", model_title, flags=re.IGNORECASE)
            model_title = re.sub(r"\b(?:pass|sale|giá)\s*[:=-]?\s*\d+(?:[.,]\d+)?\b", " ", model_title, flags=re.IGNORECASE)
            model_title = re.sub(r"\b\d{3,}\b", " ", model_title)
            model_title = " ".join(model_title.split())
            cand = extract_model_from_title(model_title, brand=brand) or extract_model_from_url(l)
            if cand and not is_invalid_model_name(cand):
                # Điểm thị giác tỷ lệ nghịch với vị trí gốc của Google Lens
                cand_score = max(0.0, 150.0 - raw_pos * 8.0)

                # Ưu tiên các kết quả tương đồng thị giác cao nhất của Google Lens
                if raw_pos <= 3:
                    cand_score += 50.0
                elif raw_pos <= 6:
                    cand_score += 25.0

                # Sàn thời trang thiết kế cao cấp (Mean BLVD, Farfetch, Revolve...)
                is_designer = any(dp in s or dp in l.lower() for dp in DESIGNER_MARKETPLACE_PLATFORMS)
                if is_designer:
                    cand_score += 50.0

                # Link sản phẩm thương mại điện tử thực sự (phân biệt với post Instagram / Facebook / TikTok)
                is_social_post = any(sm in l or sm in s for sm in ["instagram.com", "facebook.com", "tiktok.com", "threads.net"])
                if any(p in l for p in ["/products/", "/product/", "/item/"]) or ("/p/" in l and not is_social_post):
                    cand_score += 35.0
                if "pinterest" in l.lower() or "pinterest" in s:
                    cand_score -= 50.0
                # Nếu có thông tin giá niêm yết (tín hiệu trang bán hàng chính hãng)
                if m.get("price"):
                    cand_score += 25.0
                # Ưu tiên các ứng viên có tên riêng tiếng Anh/Pháp hoặc Proper Nouns
                if any(c.isupper() for c in cand):
                    cand_score += 15.0
                if len(cand.split()) <= 5:
                    cand_score += 10.0
                if cand not in candidates or cand_score > candidates[cand]:
                    candidates[cand] = cand_score

        model_name = None
        if candidates:
            model_name = max(candidates.items(), key=lambda x: x[1])[0]

        # 4. Knowledge Graph may suggest a model, but it must not assert a brand
        # without independent evidence or a verified Rentzy record.
        if not brand and knowledge_graph and isinstance(knowledge_graph, list):
            kg = knowledge_graph[0]
            if not model_name and kg.get("title"):
                model_name = kg.get("title")

        # Đảm bảo thương hiệu không bị rơi vào sàn TMĐT/bán lẻ
        if is_invalid_brand_name(brand):
            brand = None
            is_in_rentzy = False

        return {
            "brand": brand,
            "brand_hint": brand_hint,
            "is_in_rentzy": is_in_rentzy,
            "rentzy_brand_info": rentzy_brand_info,
            "model_name": model_name,
            "brand_confidence": brand_decision.confidence,
            "brand_decision_reason": brand_decision.reason,
            "brand_independent_sources": brand_decision.independent_sources,
            "query_mode": query_mode,
            "rentzy_product_ids": rentzy_product_ids,
            "articles": articles,
            "top_matches": top_matches,
            "raw_titles": raw_titles[:8],
            "visual_matches_count": len(visual_matches),
        }


reverse_search_service = GoogleLensReverseSearchService()
