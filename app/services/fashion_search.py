"""
Fashion Search Service for Rentzy.
Tra cứu thông tin, bài viết báo chí và các trang thời trang liên quan
dựa trên mẫu váy và thương hiệu nhận diện từ hình ảnh (Google Lens Fashion Mode).
"""

import logging
import time
import hashlib
from typing import Dict, List, Optional
from urllib.parse import unquote, parse_qs, urlparse
import httpx
from bs4 import BeautifulSoup

from app.core.config import settings

logger = logging.getLogger(__name__)

DEFAULT_SEARCH_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


class FashionSearchService:
    """Service tìm kiếm bài viết, tin tức thời trang thời gian thực qua web."""

    def __init__(self, cache_ttl_seconds: int = 3600, timeout_seconds: float = 6.0):
        self.cache_ttl = cache_ttl_seconds
        self.timeout = timeout_seconds
        self._memory_cache: Dict[str, tuple[float, List[Dict[str, str]]]] = {}

    def search_fashion_articles(
        self,
        keywords: Optional[List[str]] = None,
        brand: Optional[str] = None,
        model_name: Optional[str] = None,
        max_results: int = 3,
    ) -> List[Dict[str, str]]:
        """
        Tìm kiếm các bài viết, bài báo hoặc trang web giới thiệu mẫu trang phục.
        Trả về danh sách dict: [{'title': str, 'url': str, 'snippet': str}]
        """
        # 1. Xây dựng câu truy vấn tìm kiếm tối ưu
        query = self._build_search_query(keywords, brand, model_name)
        if not query:
            return []

        # 2. Kiểm tra bộ nhớ đệm
        cached = self._get_cached(query)
        if cached is not None:
            return cached[:max_results]

        # 3. Thực thi tìm kiếm
        results = self._fetch_duckduckgo_results(query, max_results=max_results)

        # 4. Lưu cache
        if results:
            self._set_cached(query, results)

        return results[:max_results]

    def _build_search_query(
        self,
        keywords: Optional[List[str]] = None,
        brand: Optional[str] = None,
        model_name: Optional[str] = None,
    ) -> str:
        """Tạo truy vấn tìm kiếm ngắn gọn, trúng trọng tâm phong cách thời trang."""
        parts = []
        if brand and brand.lower() not in ["chưa rõ", "thiết kế may đo", "chưa xác định"]:
            parts.append(brand.strip())

        if model_name and model_name.lower() not in ["đầm", "váy", "chưa rõ"]:
            parts.append(model_name.strip())

        if keywords and isinstance(keywords, list):
            for kw in keywords[:2]:
                if kw and kw.strip() and kw.strip() not in parts:
                    parts.append(kw.strip())

        if not parts:
            parts.append("đầm dạ hội dự tiệc thiết kế")

        # Thêm từ khóa ngữ cảnh thời trang nếu chưa có
        query_str = " ".join(parts)
        if "váy" not in query_str.lower() and "đầm" not in query_str.lower() and "dress" not in query_str.lower():
            query_str += " đầm váy thời trang"

        return query_str.strip()

    def _fetch_duckduckgo_results(self, query: str, max_results: int = 3) -> List[Dict[str, str]]:
        """Gửi request tìm kiếm tới DuckDuckGo HTML và bóc tách bài viết sạch."""
        headers = {
            "User-Agent": DEFAULT_SEARCH_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        params = {"q": query}

        logger.info("  ├── [FashionSearch] Tra cứu bài viết cho query: '%s'", query)
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
                resp = client.get("https://html.duckduckgo.com/html/", params=params, headers=headers)
                if resp.status_code != 200:
                    logger.warning("  └── [FashionSearch] HTTP Status: %d khi tìm kiếm '%s'", resp.status_code, query)
                    return []

                soup = BeautifulSoup(resp.text, "html.parser")
                articles: List[Dict[str, str]] = []

                for r in soup.select(".result__body"):
                    title_el = r.select_one(".result__title a")
                    snippet_el = r.select_one(".result__snippet")
                    if not title_el:
                        continue

                    raw_href = title_el.get("href", "")
                    # Giải mã URL đích thực tế nếu DuckDuckGo bao bọc dạng /l/?uddg=
                    real_url = self._unwrap_ddg_url(raw_href)
                    if not real_url or not real_url.startswith("http"):
                        continue

                    # Bỏ qua các liên kết tài trợ / quảng cáo click-tracking
                    if any(ad_marker in real_url.lower() for ad_marker in ["duckduckgo.com/y.js", "bing.com/aclick", "ad_provider=", "ad_domain="]):
                        continue

                    title = title_el.get_text(strip=True)
                    snippet = snippet_el.get_text(strip=True) if snippet_el else ""

                    # Bỏ qua các kết quả không liên quan hoặc tiêu đề trống
                    if not title:
                        continue

                    articles.append({
                        "title": title,
                        "url": real_url,
                        "snippet": snippet[:160] + "…" if len(snippet) > 160 else snippet,
                    })

                    if len(articles) >= max_results:
                        break

                logger.info("  └── [FashionSearch] Tìm thấy %d bài viết / trang web liên quan", len(articles))
                return articles

        except Exception as exc:
            logger.warning("  └── [FashionSearch:Warning] Lỗi khi tra cứu bài viết: %s", exc)
            return []

    @staticmethod
    def _unwrap_ddg_url(raw_url: str) -> str:
        """Bóc tách URL gốc từ liên kết chuyển hướng của DuckDuckGo."""
        if not raw_url:
            return ""
        try:
            parsed = urlparse(raw_url)
            query_params = parse_qs(parsed.query)
            if "uddg" in query_params and query_params["uddg"]:
                return unquote(query_params["uddg"][0])
        except Exception:
            pass
        return raw_url

    def _get_cached(self, query: str) -> Optional[List[Dict[str, str]]]:
        """Đọc kết quả từ cache."""
        now = time.time()
        key = hashlib.md5(query.lower().strip().encode("utf-8")).hexdigest()
        if key in self._memory_cache:
            ts, val = self._memory_cache[key]
            if now - ts < self.cache_ttl:
                return val
        return None

    def _set_cached(self, query: str, results: List[Dict[str, str]]):
        """Lưu kết quả vào cache."""
        key = hashlib.md5(query.lower().strip().encode("utf-8")).hexdigest()
        self._memory_cache[key] = (time.time(), results)


fashion_search_service = FashionSearchService()
