"""
Service quản lý và tra cứu Danh bạ 371 Thương hiệu đối tác chính thức của Rentzy.
Đảm bảo toàn bộ nhận diện thương hiệu và phân tích trang phục của Chatbot đều được
đối chiếu chuẩn xác (Rentzy-Centric Grounding) với hệ sinh thái thương hiệu của Rentzy.
"""

import json
import logging
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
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

    @staticmethod
    def _rss_label() -> str:
        from app.core.runtime_memory import process_rss_mb

        rss = process_rss_mb()
        return f"{rss:.1f}MiB" if rss is not None else "unavailable"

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
        self._registry_version = 0
        self._last_version_check = 0.0
        self._catalog_products_scanned = 0
        self._catalog_products_total: Optional[int] = None

        self._load_brands()

    def _maybe_refresh_database_cache(self) -> None:
        from app.core.config import settings

        if not settings.ENABLE_BRAND_REGISTRY:
            return
        now = time.monotonic()
        if now - self._last_version_check < max(5, settings.BRAND_CACHE_VERSION_CHECK_SECONDS):
            return
        self._last_version_check = now
        try:
            from app.db.postgres import SessionLocal
            from app.models.rentzy_brand import BrandSyncState

            session = SessionLocal()
            try:
                state = session.get(BrandSyncState, "rentzy_api")
                version = int(state.registry_version or 0) if state else 0
            finally:
                session.close()
            if version > self._registry_version:
                self._load_from_database()
                self._registry_version = version
        except Exception as exc:
            logger.debug("[RentzyBrandService:VersionCheck] %s", exc)

    @staticmethod
    def _generated_aliases(brand_name: str) -> Set[str]:
        """Generate aliases from brand-owned text without brand-specific code."""
        aliases: Set[str] = set()
        normalized = normalize_brand_key(brand_name)
        if normalized:
            aliases.add(normalized)
        parts = re.split(r"[/–\-&|x]|\bby\b", brand_name, flags=re.IGNORECASE)
        for part in parts:
            clean = normalize_brand_key(part)
            if clean and len(clean) >= 4 and clean not in GENERIC_BRAND_STOPWORDS:
                aliases.add(clean)
        words = [word for word in normalized.split() if word not in GENERIC_BRAND_STOPWORDS]
        if len(words) >= 2:
            acronym = "".join(word[0] for word in words if word)
            if len(acronym) >= 2:
                aliases.add(acronym)
        return aliases

    def _load_from_database(self) -> bool:
        try:
            from app.db.postgres import SessionLocal
            from app.models.rentzy_brand import BrandSyncState, RentzyBrand

            session = SessionLocal()
            try:
                rows = session.query(RentzyBrand).filter(RentzyBrand.is_active.is_(True)).all()
                if not rows:
                    return False
                brands: List[Dict[str, Any]] = []
                for row in rows:
                    try:
                        payload = json.loads(row.source_payload or "{}")
                    except (TypeError, json.JSONDecodeError):
                        payload = {}
                    payload.update({"id": row.brand_id, "name": row.name, "isEnabled": row.is_active})
                    brands.append(payload)
                self._brands = brands
                self._build_indexes()
                state = session.get(BrandSyncState, "rentzy_api")
                self._registry_version = int(state.registry_version or 0) if state else 0
                logger.info("[RentzyBrandService:DB] Đã nạp %d thương hiệu persistent từ PostgreSQL", len(brands))
                return True
            finally:
                session.close()
        except Exception as exc:
            logger.warning("[RentzyBrandService:DBFallback] Không thể nạp registry PostgreSQL: %s", exc)
            return False

    def _persist_brands(
        self,
        brands: List[Dict[str, Any]],
        *,
        complete_snapshot: bool = False,
        complete_sync: bool = False,
    ) -> Dict[str, int]:
        """Upsert canonical brands and generated aliases in one short transaction."""
        from app.db.postgres import SessionLocal
        from app.models.rentzy_brand import BrandSyncState, RentzyBrand, RentzyBrandAlias

        session = SessionLocal()
        inserted = 0
        updated = 0
        alias_changed = 0
        deactivated = 0
        now = datetime.now(timezone.utc)
        try:
            valid = {
                int(item["id"]): item
                for item in brands
                if isinstance(item, dict) and item.get("id") is not None and item.get("name")
            }
            existing = {
                row.brand_id: row
                for row in session.query(RentzyBrand).filter(RentzyBrand.brand_id.in_(list(valid))).all()
            } if valid else {}
            aliases_by_brand: Dict[int, Dict[str, Any]] = {}
            if valid:
                for alias_row in session.query(RentzyBrandAlias).filter(
                    RentzyBrandAlias.brand_id.in_(list(valid))
                ).all():
                    aliases_by_brand.setdefault(alias_row.brand_id, {})[alias_row.normalized_alias] = alias_row
            for brand_id, item in valid.items():
                name = str(item.get("name") or "").strip()
                row = existing.get(brand_id)
                if row is None:
                    row = RentzyBrand(brand_id=brand_id)
                    session.add(row)
                    inserted += 1
                logo = item.get("logo") or item.get("logoUrl")
                logo_url = f"https://img.rentzy.vn{logo}" if str(logo or "").startswith("/") else logo
                values = {
                    "name": name,
                    "normalized_name": normalize_brand_key(name),
                    "logo_url": logo_url,
                    "website_url": item.get("website") or item.get("websiteUrl"),
                    "source_payload": json.dumps(item, ensure_ascii=False, sort_keys=True),
                    "is_active": bool(item.get("isEnabled", True)),
                    "source_updated_at": str(item.get("updatedAt") or "") or None,
                }
                changed = any(getattr(row, field) != value for field, value in values.items())
                if changed:
                    for field, value in values.items():
                        setattr(row, field, value)
                    row.synced_at = now
                    if brand_id in existing:
                        updated += 1

                alias_rows = aliases_by_brand.get(brand_id, {})
                generated = self._generated_aliases(name)
                for alias_value in generated:
                    alias_row = alias_rows.get(alias_value)
                    if alias_row is None:
                        alias_row = RentzyBrandAlias(
                            brand_id=brand_id,
                            alias=alias_value,
                            normalized_alias=alias_value,
                            alias_type="generated",
                        )
                        session.add(alias_row)
                        alias_changed += 1
                    elif not alias_row.is_active:
                        alias_row.is_active = True
                        alias_changed += 1
                for alias_key, alias_row in alias_rows.items():
                    if alias_row.alias_type == "generated" and alias_key not in generated:
                        if alias_row.is_active:
                            alias_row.is_active = False
                            alias_changed += 1

            if complete_snapshot and valid:
                deactivated = session.query(RentzyBrand).filter(
                    ~RentzyBrand.brand_id.in_(list(valid)),
                    RentzyBrand.is_active.is_(True),
                ).update(
                    {RentzyBrand.is_active: False},
                    synchronize_session=False,
                )

            state = session.get(BrandSyncState, "rentzy_api")
            if state is None:
                state = BrandSyncState(source="rentzy_api")
                session.add(state)
            if complete_sync:
                state.status = "complete"
                state.phase = "complete"
                state.brands_total = len(valid)
                state.brands_processed = len(valid)
                state.inserted = inserted
                state.updated = updated
                state.deactivated = deactivated
                state.last_error = None
                state.finished_at = now
                state.updated_at = now
            if inserted or updated or alias_changed or deactivated:
                state.registry_version = int(state.registry_version or 0) + 1
            session.commit()
            self._registry_version = int(state.registry_version or 0)
            if complete_sync:
                logger.info(
                    "[RentzyBrandService:SyncDone] Total=%d Inserted=%d Updated=%d RegistryVersion=%d",
                    len(valid),
                    inserted,
                    updated,
                    self._registry_version,
                )
            return {"inserted": inserted, "updated": updated, "deactivated": deactivated, "total": len(valid)}
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def _begin_persistent_sync(self) -> bool:
        from sqlalchemy import or_
        from app.core.config import settings
        from app.db.postgres import SessionLocal
        from app.models.rentzy_brand import BrandSyncState

        session = SessionLocal()
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=max(60, settings.BRAND_SYNC_STALE_SECONDS))
        try:
            state = session.get(BrandSyncState, "rentzy_api")
            if state is None:
                state = BrandSyncState(source="rentzy_api")
                session.add(state)
                session.flush()
            claimed = session.query(BrandSyncState).filter(
                BrandSyncState.source == "rentzy_api",
                or_(
                    BrandSyncState.status != "running",
                    BrandSyncState.started_at.is_(None),
                    BrandSyncState.updated_at < cutoff,
                ),
            ).update({
                BrandSyncState.status: "running",
                BrandSyncState.phase: "fetching",
                BrandSyncState.brands_total: 0,
                BrandSyncState.brands_processed: 0,
                BrandSyncState.inserted: 0,
                BrandSyncState.updated: 0,
                BrandSyncState.deactivated: 0,
                BrandSyncState.last_error: None,
                BrandSyncState.started_at: now,
                BrandSyncState.finished_at: None,
                BrandSyncState.updated_at: now,
            }, synchronize_session=False)
            session.commit()
            if claimed:
                logger.info("[RentzyBrandService:SyncClaimed] Đã nhận tiến trình đồng bộ brand")
            return bool(claimed)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def claim_sync(self) -> bool:
        """Atomically claim a sync, including recovery of a stale worker."""
        return self._begin_persistent_sync()

    def _mark_sync_error(self, error: Exception) -> None:
        try:
            from app.db.postgres import SessionLocal
            from app.models.rentzy_brand import BrandSyncState

            session = SessionLocal()
            try:
                state = session.get(BrandSyncState, "rentzy_api")
                if state:
                    state.status = "error"
                    state.phase = "error"
                    state.last_error = str(error)
                    now = datetime.now(timezone.utc)
                    state.finished_at = now
                    state.updated_at = now
                    session.commit()
            finally:
                session.close()
        except Exception:
            pass

    def _update_sync_progress(
        self,
        phase: str,
        *,
        brands_total: Optional[int] = None,
        brands_processed: Optional[int] = None,
    ) -> None:
        """Persist coarse progress so every Render worker reports the same state."""
        from app.db.postgres import SessionLocal
        from app.models.rentzy_brand import BrandSyncState

        session = SessionLocal()
        try:
            state = session.get(BrandSyncState, "rentzy_api")
            if state is None or state.status != "running":
                return
            state.phase = phase
            if brands_total is not None:
                state.brands_total = max(0, int(brands_total))
            if brands_processed is not None:
                state.brands_processed = max(0, int(brands_processed))
            state.updated_at = datetime.now(timezone.utc)
            session.commit()
            logger.info(
                "[RentzyBrandService:Progress] phase=%s brands=%d/%d catalog_products=%d/%s rss=%s",
                state.phase,
                int(state.brands_processed or 0),
                int(state.brands_total or 0),
                self._catalog_products_scanned,
                self._catalog_products_total or "unknown",
                self._rss_label(),
            )
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def sync_status(self) -> Dict[str, Any]:
        from app.core.runtime_memory import process_rss_mb
        from app.core.config import settings
        from app.db.postgres import SessionLocal
        from app.models.rentzy_brand import BrandSyncState, RentzyBrand, RentzyBrandAlias

        session = SessionLocal()
        try:
            state = session.get(BrandSyncState, "rentzy_api")
            registry_total = session.query(RentzyBrand).filter(RentzyBrand.is_active.is_(True)).count()
            aliases_total = session.query(RentzyBrandAlias).filter(RentzyBrandAlias.is_active.is_(True)).count()
            now = datetime.now(timezone.utc)
            heartbeat = (state.updated_at or state.started_at) if state else None
            if heartbeat and heartbeat.tzinfo is None:
                heartbeat = heartbeat.replace(tzinfo=timezone.utc)
            stale_after = max(60, settings.BRAND_SYNC_STALE_SECONDS)
            is_stale = bool(
                state
                and state.status == "running"
                and heartbeat
                and (now - heartbeat).total_seconds() > stale_after
            )
            status_value = "interrupted" if is_stale else (state.status if state else "idle")
            phase_value = "interrupted" if is_stale else (state.phase if state else "idle")
            brands_total = int(state.brands_total or 0) if state else 0
            brands_processed = int(state.brands_processed or 0) if state else 0
            if status_value == "complete":
                progress_percent = 100
            elif phase_value == "fetching":
                progress_percent = 5
            elif phase_value == "catalog_discovery":
                ratio = brands_processed / brands_total if brands_total else 0.0
                progress_percent = min(75, 15 + round(ratio * 60))
            elif phase_value == "persisting":
                ratio = brands_processed / brands_total if brands_total else 0.0
                progress_percent = min(95, 80 + round(ratio * 15))
            else:
                progress_percent = 0
            return {
                "status": status_value,
                "phase": phase_value,
                "running": bool(state and state.status == "running" and not is_stale),
                "is_stale": is_stale,
                "brands_total": brands_total,
                "brands_processed": brands_processed,
                "registry_brands_total": registry_total,
                "aliases_total": aliases_total,
                "progress_percent": progress_percent,
                "registry_version": int(state.registry_version or 0) if state else 0,
                "inserted": int(state.inserted or 0) if state else 0,
                "updated": int(state.updated or 0) if state else 0,
                "deactivated": int(state.deactivated or 0) if state else 0,
                "last_error": state.last_error if state else None,
                "started_at": state.started_at.isoformat() if state and state.started_at else None,
                "finished_at": state.finished_at.isoformat() if state and state.finished_at else None,
                "heartbeat_at": heartbeat.isoformat() if heartbeat else None,
                "stale_after_seconds": stale_after,
                "catalog_products_scanned": self._catalog_products_scanned,
                "catalog_products_total": self._catalog_products_total,
                "rss_mb": process_rss_mb(),
            }
        finally:
            session.close()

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
                            self._persist_brands(self._brands, complete_snapshot=False)
                        except Exception as persist_exc:
                            logger.warning("[RentzyBrandService:FallbackPersist] %s", persist_exc)
        except Exception as exc:
            logger.warning("[RentzyBrandService:FallbackError] Lỗi khi tải thương hiệu từ API: %s", exc)

    def _load_brands(self) -> None:
        """Đọc danh sách thương hiệu từ file snapshot json."""
        if self._load_from_database():
            return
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
            try:
                self._persist_brands(self._brands, complete_snapshot=True)
                logger.info("[RentzyBrandService:Bootstrap] Đã seed registry thương hiệu vào PostgreSQL")
            except Exception as persist_exc:
                logger.warning("[RentzyBrandService:BootstrapWarning] Không thể seed PostgreSQL: %s", persist_exc)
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
                meaningful_words = [word for word in words_in_name if word not in GENERIC_BRAND_STOPWORDS]
                acronym = "".join(word[0] for word in meaningful_words if word)
                if len(acronym) >= 2:
                    aliases.add(acronym)

            for al in aliases:
                # Nếu chưa có hoặc ưu tiên brand có ID thấp hơn/chuẩn hơn
                if al not in self._alias_map:
                    self._alias_map[al] = b

        # Sắp xếp các alias theo độ dài giảm dần (ưu tiên match cụm từ dài trước cụm từ ngắn)
        self._sorted_aliases = sorted(
            self._alias_map.items(),
            key=lambda x: len(x[0]),
            reverse=True,
        )

    def get_brand_by_id(self, brand_id: Optional[int]) -> Optional[Dict[str, Any]]:
        """Lấy thông tin thương hiệu Rentzy theo ID. Hỗ trợ JIT Dynamic Discovery nếu là ID mới."""
        self._maybe_refresh_database_cache()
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
                            self._persist_brands([b], complete_snapshot=False)
                        except Exception as persist_exc:
                            logger.warning("[RentzyBrandService:JITPersist] %s", persist_exc)
                        return b
        except Exception as exc:
            logger.debug("[RentzyBrandService:JITError] Không thể nạp brand ID %d: %s", bid, exc)

        return None

    def sync_new_brands(self, *, already_claimed: bool = False) -> Dict[str, Any]:
        """
        Đồng bộ toàn diện các thương hiệu mới nhất từ Rentzy API (https://api.rentzy.vn/v1/brand).
        Tự động phát hiện các brand ID chưa có trong danh bạ và nạp bổ sung.
        """
        import httpx
        started = time.perf_counter()
        self._catalog_products_scanned = 0
        self._catalog_products_total = None
        if not already_claimed and not self._begin_persistent_sync():
            return {
                "success": False,
                "reason": "sync_already_running",
                "new_brands": 0,
                "total_brands": len(self._brands),
            }
        from app.services.sync_coordinator import sync_coordinator
        if not sync_coordinator.claim("brands"):
            active = sync_coordinator.active()
            self._mark_sync_error(RuntimeError(f"another sync is running: {active}"))
            return {"success": False, "reason": "other_sync_running", "active_sync": active}
        logger.info("[RentzyBrandService:Sync] Bắt đầu đồng bộ danh mục thương hiệu từ Rentzy API...")
        try:
            with httpx.Client(timeout=10.0) as client:
                res = client.get("https://api.rentzy.vn/v1/brand")
                if res.status_code != 200:
                    logger.warning("[RentzyBrandService:Sync] Không thể truy vấn v1/brand (HTTP %d)", res.status_code)
                    self._mark_sync_error(RuntimeError(f"HTTP {res.status_code}"))
                    return {"success": False, "error": f"HTTP {res.status_code}", "new_brands": 0, "total_brands": len(self._brands)}

                data = res.json()
                total = int(data.get("total", 0) or 0) if isinstance(data, dict) else 0
                api_items = data.get("items", []) if isinstance(data, dict) else data
                api_items = api_items if isinstance(api_items, list) else []
                existing_ids = set(self._id_map.keys())
                merged = {
                    int(item["id"]): item
                    for item in self._brands
                    if isinstance(item, dict) and item.get("id") is not None and item.get("name")
                }
                for item in api_items:
                    if isinstance(item, dict) and item.get("id") is not None and item.get("name"):
                        item["name"] = str(item["name"]).strip()
                        merged[int(item["id"])] = item

                self._update_sync_progress(
                    "catalog_discovery" if total > len(merged) else "persisting",
                    brands_total=max(total, len(merged)),
                    brands_processed=len(merged),
                )

                # The public brand endpoint currently exposes a total but does not
                # paginate all rows. Discover only brand IDs referenced by the live
                # catalog, rather than guessing a sequential ID range. This remains
                # correct when IDs are sparse or deleted.
                if total > len(merged):
                    from app.services.rentzy_catalog import rentzy_catalog_service

                    try:
                        def track_discovery(products_scanned, _brands, total_products):
                            self._catalog_products_scanned = products_scanned
                            if total_products is not None:
                                self._catalog_products_total = total_products
                            self._update_sync_progress(
                                "catalog_discovery",
                                brands_total=max(total, len(merged)),
                                brands_processed=len(merged),
                            )

                        catalog_brands = rentzy_catalog_service.list_catalog_brand_references(
                            progress_callback=track_discovery
                        )
                    except Exception as discovery_exc:
                        # Keep the last complete registry usable when the catalog
                        # endpoint is temporarily unavailable. A later admin or
                        # startup sync can resume discovery safely.
                        logger.warning(
                            "[RentzyBrandService:CatalogDiscoveryWarning] %s",
                            discovery_exc,
                        )
                        catalog_brands = {}
                    missing_ids = sorted(set(catalog_brands) - set(merged))
                    for index, bid in enumerate(missing_ids, start=1):
                        brand: Optional[Dict[str, Any]] = None
                        try:
                            detail = client.get(f"https://api.rentzy.vn/v1/brand/{bid}")
                            if detail.status_code == 200 and isinstance(detail.json(), dict):
                                brand = detail.json()
                        except Exception as detail_exc:
                            logger.debug("[RentzyBrandService:Discovery] ID %s: %s", bid, detail_exc)
                        if not brand or not brand.get("name"):
                            fallback_name = catalog_brands.get(bid)
                            brand = {"id": bid, "name": fallback_name} if fallback_name else None
                        if brand and brand.get("name"):
                            brand["name"] = str(brand["name"]).strip()
                            merged[bid] = brand
                        if index % 20 == 0 or index == len(missing_ids):
                            self._update_sync_progress(
                                "catalog_discovery",
                                brands_total=max(total, len(merged)),
                                brands_processed=len(merged),
                            )

                self._brands = [merged[bid] for bid in sorted(merged)]
                self._build_indexes()
                newly_added = [item for bid, item in merged.items() if bid not in existing_ids]
                self._update_sync_progress(
                    "persisting",
                    brands_total=max(total, len(self._brands)),
                    brands_processed=len(self._brands),
                )
                if newly_added:
                    logger.info("[RentzyBrandService:Sync] Đã nạp thành công %d thương hiệu mới (Tổng: %d)", len(newly_added), len(self._brands))
                persist_result = self._persist_brands(
                    self._brands,
                    complete_snapshot=bool(total and len(self._brands) >= total),
                    complete_sync=True,
                )
                logger.info(
                    "[RentzyBrandService:SyncTiming] elapsed=%.1fs scanned=%d inserted=%d updated=%d rss=%s",
                    time.perf_counter() - started,
                    self._catalog_products_scanned,
                    persist_result["inserted"],
                    persist_result["updated"],
                    self._rss_label(),
                )

                return {
                    "success": True,
                    "new_brands": len(newly_added),
                    "total_brands": len(self._brands),
                    "newly_added_names": [b["name"] for b in newly_added[:10]],
                    "persistent": True,
                    "registry_inserted": persist_result["inserted"],
                    "registry_updated": persist_result["updated"],
                }

        except Exception as exc:
            self._mark_sync_error(exc)
            logger.error("[RentzyBrandService:SyncError] Lỗi khi đồng bộ thương hiệu: %s", exc)
            return {"success": False, "error": str(exc), "new_brands": 0, "total_brands": len(self._brands)}
        finally:
            sync_coordinator.release("brands")

    def get_all_brands(self) -> List[Dict[str, Any]]:
        """Trả về toàn bộ danh sách thương hiệu đối tác của Rentzy."""
        self._maybe_refresh_database_cache()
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
        self._maybe_refresh_database_cache()
        if not text:
            return None

        # Nếu đầu vào có dấu hiệu của URL, tiền xử lý loại bỏ các slug kỹ thuật TMĐT
        clean_input = sanitize_url_for_brand_matching(text) if ("/" in text or "http" in text.lower()) else text
        norm_text = normalize_brand_key(clean_input)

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
