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
from app.services.rentzy_brands import rentzy_brand_service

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

        # 1. Instagram / Threads / TikTok handle
        if any(sm in netloc for sm in ["instagram.com", "threads.net", "tiktok.com"]):
            raw_parts = [p for p in path.split("/") if p]
            # Nếu URL có dạng /p/{id} hoặc /reel/{id} thì không chứa username handle
            if raw_parts and raw_parts[0] in ["p", "reel", "reels", "stories", "tv", "explore", "share"]:
                return None
            if raw_parts:
                handle = raw_parts[0]
                if 3 <= len(handle) <= 30 and not is_invalid_brand_name(handle):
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
    m_by = re.search(r"\bby\s+([A-Za-zÀ-ỹ0-9\s'\.!]+?)(?:\s+(?:on|at)\b|[-–|•,]|$)", title, re.IGNORECASE)
    if m_by:
        cand = m_by.group(1).strip()
        if not is_invalid_brand_name(cand) and 1 <= len(cand.split()) <= 4:
            if not any(fn in cand.lower() for fn in FASHION_MODEL_NOUNS):
                return cand.strip()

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

    # 1. Nguồn Rentzy
    if "rentzy.vn" in link or "rentzy" in source:
        # Nếu chỉ là trang danh mục chung chung (all-categories, must-have, etc.) thì không cộng điểm tối đa
        if any(cat in link for cat in ["all-categories", "categories=", "danh-muc", "collections"]):
            score += 50.0
        else:
            score += 150.0

    # 2. Khớp trực tiếp thương hiệu đối tác Rentzy
    matched_partner = rentzy_brand_service.match_brand(raw_title) or rentzy_brand_service.match_brand(link) or rentzy_brand_service.match_brand(source)
    if matched_partner:
        score += 100.0
        # BONUS ĐẶC BIỆT: Nếu tiêu đề chứa cả thương hiệu đối tác VÀ tên mẫu thiết kế/thời trang cụ thể
        cand_model = extract_model_from_title(raw_title, brand=matched_partner.get("name"))
        if cand_model and not is_invalid_model_name(cand_model) and len(cand_model.split()) >= 2:
            score += 150.0  # Nguồn cực kỳ giá trị: Brand + Model ăn khớp hoàn hảo!

    # 3. Tên miền Việt Nam (.vn)
    if any(d in link for d in [".vn/", ".com.vn", ".vn?", ".vn#"]) or link.endswith(".vn"):
        score += 80.0

    # 4. Mạng xã hội Lookbook thời trang chính thức (Instagram, Facebook, TikTok, Threads)
    if any(s in link or s in source for s in ["instagram.com", "facebook.com", "tiktok.com", "threads.net"]):
        score += 50.0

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

    def _prepare_image_for_upload(self, image_bytes: bytes, max_kb: int = 480, max_dimension: int = 1200) -> bytes:
        """Nén nhẹ hoặc thu nhỏ ảnh nếu dung lượng quá 500KB hoặc kích thước quá lớn."""
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                w, h = img.size
                if len(image_bytes) <= max_kb * 1024 and max(w, h) <= max_dimension:
                    return image_bytes

                if img.mode in ("RGBA", "P"):
                    img = img.convert("RGB")

                # Resize nếu kích thước vượt quá max_dimension
                if max(w, h) > max_dimension:
                    scale = max_dimension / max(w, h)
                    img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)

                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=82, optimize=True)
                return buf.getvalue()
        except Exception as exc:
            logger.warning("[GoogleLens:Warning] Lỗi nén ảnh trước upload: %s", exc)
            return image_bytes

    def search_by_image(self, image_bytes: bytes) -> Optional[Dict[str, Any]]:
        """
        Gửi ảnh lên Google Lens qua SerpApi.
        Hỗ trợ xoay vòng đa key (Multi-Key Rotation Pool):
        - Nếu key hiện tại hết hạn quota (429 hoặc out of searches), tự động chuyển sang key tiếp theo.
        - Nếu toàn bộ key đều cạn kiệt, âm thầm fallback sang Gemini Vision.
        """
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

        img_hash = self._get_image_hash(image_bytes)
        now = time.time()
        cached = self._cache.get(img_hash)
        if cached and (now - cached.get("timestamp", 0) < self._cache_ttl):
            logger.info("  ├── [GoogleLens:Cache] Lấy kết quả Google Lens từ Cache cho hash=%s", img_hash[:8])
            return cached.get("data")

        try:
            logger.info("  ├── [GoogleLens:Start] Bắt đầu quét ảnh ngược qua Google Lens Engine (%d keys cấu hình)...", len(api_keys))
            prepared_bytes = self._prepare_image_for_upload(image_bytes)

            with httpx.Client(timeout=self.timeout) as client:
                total_avail = len(available_keys)
                start_offset = self._current_key_idx % total_avail
                ordered_keys = available_keys[start_offset:] + available_keys[:start_offset]

                for idx, current_key in enumerate(ordered_keys, 1):
                    masked_key = f"{current_key[:6]}...{current_key[-4:]}" if len(current_key) > 10 else "***"
                    logger.info("  ├── [GoogleLens:Key] Đang dùng Key %d/%d (%s)...", idx, len(ordered_keys), masked_key)

                    # 1. Upload ảnh lấy image_id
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
                                "  └── [GoogleLens:Warning] Upload ảnh thất bại HTTP %d: %s",
                                upload_resp.status_code,
                                upload_resp.text[:120]
                            )
                            continue

                    image_id = upload_json.get("image_id")

                    # 2. Truy vấn kết quả Google Lens với Geolocation Việt Nam (gl=vn, location=Vietnam, google_domain=google.com.vn)
                    search_params = {
                        "engine": "google_lens",
                        "image_id": image_id,
                        "api_key": current_key,
                        "hl": "vi",
                        "gl": "vn",
                        "google_domain": "google.com.vn",
                        "location": "Vietnam",
                    }
                    try:
                        search_resp = client.get(self.search_url, params=search_params)
                    except Exception as search_err:
                        logger.warning("  ├── [GoogleLens:NetworkError] Lỗi kết nối khi query Lens: %s", search_err)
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
                                search_resp.status_code
                            )
                            self._exhausted_keys.add(current_key)
                            continue
                        else:
                            logger.warning(
                                "  └── [GoogleLens:Warning] Query Lens thất bại HTTP %d: %s",
                                search_resp.status_code,
                                search_resp.text[:120]
                            )
                            continue

                    # Nếu thành công: Cập nhật vị trí key đang hoạt động tốt
                    try:
                        self._current_key_idx = api_keys.index(current_key)
                    except ValueError:
                        self._current_key_idx = 0

                    # 3. Phân tích bóc tách thực thể thương hiệu & mẫu váy
                    parsed_result = self._parse_lens_results(search_json or {})

                    # Lưu cache
                    if parsed_result:
                        self._cache[img_hash] = {"data": parsed_result, "timestamp": now}
                        logger.info(
                            "  └── [GoogleLens:Done] Nhận diện thành công với Key %s: Brand='%s', Model='%s', Matches=%d",
                            masked_key,
                            parsed_result.get("brand"),
                            parsed_result.get("model_name"),
                            len(parsed_result.get("articles", [])),
                        )

                    return parsed_result

            logger.warning("  └── [GoogleLens:Fallback] Đã thử qua tất cả các Key khả dụng nhưng không thành công -> Fallback sang Gemini Vision.")
            return None

        except Exception as exc:
            logger.warning("  └── [GoogleLens:Error] Lỗi khi tra cứu Google Lens: %s", exc)
            return None

    def _parse_lens_results(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Trích xuất thương hiệu, tên sản phẩm và danh sách link từ phản hồi SerpApi Google Lens."""
        raw_visual_matches = data.get("visual_matches", [])
        knowledge_graph = data.get("knowledge_graph", [])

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

        # Thu thập danh sách tiêu đề khớp từ Google Lens sau khi đã Re-rank
        raw_titles = [item.get("title", "").strip() for item in visual_matches if item.get("title")]

        # Thu thập các ứng viên thương hiệu theo cơ chế biểu quyết đồng thuận (Consensus Voting)
        brand_candidates: Dict[str, Dict[str, Any]] = {}

        def add_brand_candidate(name: Optional[str], weight: float):
            if not name or is_invalid_brand_name(name):
                return
            clean_name = name.strip()
            clean_name = re.sub(r"^[@#]+", "", clean_name).strip()
            if clean_name.lower() in [fn.lower() for fn in FASHION_MODEL_NOUNS]:
                return

            # Nếu là thương hiệu đối tác chính thức của Rentzy: tăng trọng số vượt trội và lấy tên chuẩn
            matched_rentzy = rentzy_brand_service.match_brand(clean_name)
            if matched_rentzy:
                clean_name = matched_rentzy.get("name") or clean_name
                weight += 100.0
            elif rentzy_brand_service.is_partner_brand(clean_name):
                canonical = rentzy_brand_service.get_canonical_brand_name(clean_name)
                clean_name = canonical or clean_name
                weight += 100.0

            key = clean_name.lower()
            if key not in brand_candidates:
                brand_candidates[key] = {
                    "score": weight,
                    "display_name": clean_name
                }
            else:
                brand_candidates[key]["score"] += weight
                if any(c.isupper() for c in clean_name) and not any(c.isupper() for c in brand_candidates[key]["display_name"]):
                    brand_candidates[key]["display_name"] = clean_name

        # 2. Quét visual_matches đã được Re-rank để thu thập bài viết và biểu quyết thương hiệu
        for item in visual_matches:
            title = item.get("title", "").strip()
            source = item.get("source", "").strip()
            link = item.get("link", "").strip()
            price_info = item.get("price", {})
            price_str = price_info.get("value") if isinstance(price_info, dict) else str(price_info) if price_info else ""

            if not title or not link:
                continue

            priority = score_visual_match(item)
            rank_multiplier = max(0.5, 1.0 + priority / 100.0)

            if len(top_matches) < 6:
                top_matches.append({
                    "title": title,
                    "source": source,
                    "link": link,
                    "priority_score": priority,
                })

            # Kiểm tra xem có khớp thương hiệu Rentzy trực tiếp không
            rentzy_match = rentzy_brand_service.match_brand(title) or rentzy_brand_service.match_brand(link) or rentzy_brand_service.match_brand(source)
            if rentzy_match:
                cand_m = extract_model_from_title(title, brand=rentzy_match["name"])
                model_synergy = 2.0 if (cand_m and not is_invalid_model_name(cand_m) and len(cand_m.split()) >= 2) else 1.0
                add_brand_candidate(rentzy_match["name"], 50.0 * rank_multiplier * model_synergy)

            # Biểu quyết thương hiệu từ tiêu đề (trọng số 4.0 * rank_multiplier)
            b_title = extract_brand_from_title(title)
            if b_title:
                add_brand_candidate(b_title, 4.0 * rank_multiplier)

            # Biểu quyết thương hiệu từ nguồn (trọng số 2.0 * rank_multiplier nếu không phải sàn TMĐT / báo chí)
            if source and not is_invalid_brand_name(source):
                add_brand_candidate(source, 2.0 * rank_multiplier)

            # Biểu quyết thương hiệu từ domain/handle (trọng số 1.0 * rank_multiplier)
            b_domain = extract_brand_from_domain_or_link(link)
            if b_domain:
                add_brand_candidate(b_domain, 1.0 * rank_multiplier)

            if len(articles) < 4:
                snippet = f"Nguồn: {source}" + (f" | Giá: {price_str}" if price_str else "")
                articles.append({
                    "title": title,
                    "url": link,
                    "snippet": snippet,
                })

        # Chọn thương hiệu có điểm biểu quyết đồng thuận cao nhất
        if brand_candidates:
            sorted_brands = sorted(brand_candidates.values(), key=lambda x: x["score"], reverse=True)
            top_brand = sorted_brands[0]["display_name"]

            # Kiểm tra đối chiếu với Rentzy
            if rentzy_brand_service.is_partner_brand(top_brand):
                brand = rentzy_brand_service.get_canonical_brand_name(top_brand)
                is_in_rentzy = True
                rentzy_brand_info = rentzy_brand_service.match_brand(brand)
            else:
                # Nếu từ target platform (như Instagram, Facebook tại VN): giữ tên nhưng đánh dấu is_in_rentzy = False
                brand = top_brand
                is_in_rentzy = False

        # 3. Thuật toán trích xuất TÊN MẪU THIẾT KẾ (Fashion Model Extraction)
        # Sử dụng độ tương đồng hình ảnh thị giác (raw position từ Google Lens) kết hợp tín hiệu trang sản phẩm
        # Ưu tiên các kết quả Top 1-15 của Google Lens và các sàn thời trang thiết kế uy tín
        matches_for_model = visual_matches if visual_matches else raw_visual_matches
        candidates: Dict[str, float] = {}
        for idx, m in enumerate(matches_for_model):
            t = m.get("title", "").strip()
            l = m.get("link", "").strip()
            s = (m.get("source") or "").strip().lower()
            
            # Vị trí gốc trong kết quả thị giác Google Lens (raw visual match index)
            try:
                raw_pos = raw_visual_matches.index(m) + 1
            except ValueError:
                raw_pos = idx + 1

            # Bỏ qua các kết quả quá xa (từ vị trí 25 trở đi) để tránh nhiễu từ các phụ kiện hoặc đồ tương tự khác
            if raw_pos > 25:
                continue

            cand = extract_model_from_title(t, brand=brand) or extract_model_from_url(l)
            if cand and not is_invalid_model_name(cand):
                # Điểm thị giác tỷ lệ nghịch với vị trí gốc của Google Lens
                cand_score = max(0.0, 120.0 - raw_pos * 4.0)

                # Top 5 thị giác xuất sắc nhất của Google Lens
                if raw_pos <= 5:
                    cand_score += 40.0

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

        # 4. Fallback lấy từ knowledge_graph nếu chưa tìm được thương hiệu từ visual_matches
        if not brand and knowledge_graph and isinstance(knowledge_graph, list):
            kg = knowledge_graph[0]
            if not model_name and kg.get("title"):
                model_name = kg.get("title")
            if kg.get("subtitle") and not is_invalid_brand_name(kg.get("subtitle")):
                brand = kg.get("subtitle")

        # Đảm bảo thương hiệu không bị rơi vào sàn TMĐT/bán lẻ
        if is_invalid_brand_name(brand):
            brand = None
            is_in_rentzy = False

        return {
            "brand": brand,
            "is_in_rentzy": is_in_rentzy,
            "rentzy_brand_info": rentzy_brand_info,
            "model_name": model_name,
            "articles": articles,
            "top_matches": top_matches,
            "raw_titles": raw_titles[:8],
            "visual_matches_count": len(visual_matches),
        }


reverse_search_service = GoogleLensReverseSearchService()
