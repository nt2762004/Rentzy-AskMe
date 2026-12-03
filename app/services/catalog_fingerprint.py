"""Fast catalog-first image identity lookup backed by PostgreSQL fingerprints."""

from __future__ import annotations

from dataclasses import dataclass
import gc
import hashlib
import json
import logging
import time
from collections import OrderedDict
from threading import RLock
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.core.config import settings
from app.core.observability import log_agent_event
from app.core.runtime_memory import process_rss_mb
from app.db.postgres import SessionLocal
from app.models.product_visual_fingerprint import ProductVisualFingerprint
from app.services.visual_fingerprint import (
    FINGERPRINT_VERSION,
    build_perceptual_hashes,
    regional_hash_match_stats,
)


logger = logging.getLogger(__name__)


def _rss_label() -> str:
    rss_mb = process_rss_mb()
    return f"{rss_mb:.1f}MiB" if rss_mb is not None else "unavailable"


def _decode_hashes(raw: str) -> Tuple[int, ...]:
    try:
        values = json.loads(raw or "[]")
        if isinstance(values, dict):
            values = values.get("hashes") or []
        return tuple(int(value, 16) if isinstance(value, str) else int(value) for value in values)
    except (TypeError, ValueError, json.JSONDecodeError):
        return ()


def fingerprint_version(raw: str) -> int:
    try:
        payload = json.loads(raw or "[]")
        return int(payload.get("version") or 1) if isinstance(payload, dict) else 1
    except (TypeError, ValueError, json.JSONDecodeError):
        return 0


def encode_hashes(values: Sequence[int]) -> str:
    return json.dumps(
        {
            "version": FINGERPRINT_VERSION,
            "hashes": [f"{value:032x}" for value in values],
        },
        separators=(",", ":"),
    )


@dataclass(frozen=True, slots=True)
class CatalogProductMetadata:
    product_id: str
    product_name: str
    brand_id: Optional[str]
    brand_name: Optional[str]
    category: Optional[str]
    detail_url: Optional[str]
    primary_image_url: Optional[str]
    image_urls: Tuple[str, ...]
    description: str
    rental_price: Optional[int]
    sale_price: Optional[int]

    def as_product(self, *, fallback_image_url: Optional[str] = None) -> Dict[str, Any]:
        return {
            "product_id": self.product_id,
            "name": self.product_name,
            "brand_id": self.brand_id,
            "brand_name": self.brand_name,
            "brand": self.brand_name,
            "category": self.category,
            "description": self.description,
            "primary_image_url": self.primary_image_url or fallback_image_url,
            "image_urls": list(self.image_urls),
            "detail_url": self.detail_url,
            "rental_price": self.rental_price,
            "sale_price": self.sale_price,
        }


@dataclass(frozen=True, slots=True, init=False)
class CatalogFingerprintEntry:
    product: CatalogProductMetadata
    image_url: str
    image_role: str
    content_sha256: str
    perceptual_hashes: Tuple[int, ...]

    def __init__(
        self,
        *,
        image_url: str,
        image_role: str,
        content_sha256: str,
        perceptual_hashes: Tuple[int, ...],
        product: Optional[CatalogProductMetadata] = None,
        product_id: Optional[str] = None,
        product_name: str = "",
        brand_id: Optional[str] = None,
        brand_name: Optional[str] = None,
        category: Optional[str] = None,
        detail_url: Optional[str] = None,
        primary_image_url: Optional[str] = None,
        image_urls: Tuple[str, ...] = (),
        description: str = "",
        rental_price: Optional[int] = None,
        sale_price: Optional[int] = None,
    ) -> None:
        if product is None:
            if product_id is None:
                raise ValueError("product_id is required when product metadata is omitted")
            product = CatalogProductMetadata(
                product_id=str(product_id),
                product_name=product_name,
                brand_id=str(brand_id) if brand_id is not None else None,
                brand_name=brand_name,
                category=category,
                detail_url=detail_url,
                primary_image_url=primary_image_url,
                image_urls=tuple(image_urls),
                description=description,
                rental_price=rental_price,
                sale_price=sale_price,
            )
        elif product_id is not None or product_name:
            product = CatalogProductMetadata(
                product_id=str(product_id or product.product_id),
                product_name=product_name or product.product_name,
                brand_id=str(brand_id) if brand_id is not None else product.brand_id,
                brand_name=brand_name if brand_name is not None else product.brand_name,
                category=category if category is not None else product.category,
                detail_url=detail_url if detail_url is not None else product.detail_url,
                primary_image_url=(
                    primary_image_url
                    if primary_image_url is not None
                    else product.primary_image_url
                ),
                image_urls=tuple(image_urls) if image_urls else product.image_urls,
                description=description or product.description,
                rental_price=(
                    rental_price if rental_price is not None else product.rental_price
                ),
                sale_price=sale_price if sale_price is not None else product.sale_price,
            )
        object.__setattr__(self, "product", product)
        object.__setattr__(self, "image_url", image_url)
        object.__setattr__(self, "image_role", image_role)
        object.__setattr__(self, "content_sha256", content_sha256)
        object.__setattr__(self, "perceptual_hashes", tuple(perceptual_hashes))

    @property
    def product_id(self) -> str:
        return self.product.product_id

    def as_product(self) -> Dict[str, Any]:
        return self.product.as_product(fallback_image_url=self.image_url)


@dataclass(frozen=True, slots=True)
class CatalogFingerprintMatch:
    product: Dict[str, Any]
    related_products: Tuple[Dict[str, Any], ...]
    distance: int
    exact_bytes: bool
    evidence_source: str
    matched_regions: int = 0


@dataclass(frozen=True, slots=True)
class CatalogFingerprintCandidate:
    """Non-authoritative catalog candidate retained for downstream recall."""

    product: Dict[str, Any]
    distance: int
    matched_regions: int
    matched_image_url: str


class CatalogFingerprintService:
    def __init__(self) -> None:
        self._entries: Tuple[CatalogFingerprintEntry, ...] = ()
        self._by_sha: Dict[str, Tuple[CatalogFingerprintEntry, ...]] = {}
        self._products_by_id: Dict[str, CatalogProductMetadata] = {}
        self._loaded = False
        self._reloading = False
        self._memory_limited = False
        self._lock = RLock()
        self._rank_cache: "OrderedDict[str, Tuple[Tuple[int, int, CatalogFingerprintEntry], ...]]" = OrderedDict()

    def warm_cache(self) -> int:
        """Load the durable fingerprint snapshot into process memory."""
        started = time.perf_counter()
        batch_size = max(1, int(settings.CATALOG_FINGERPRINT_LOAD_BATCH_SIZE))
        log_interval = max(1, int(settings.CATALOG_FINGERPRINT_LOAD_LOG_INTERVAL))
        logger.info(
            "[CatalogFingerprint:CacheStart] batch_size=%d rss=%s",
            batch_size,
            _rss_label(),
        )
        session = SessionLocal()
        try:
            rows = (
                session.query(
                    ProductVisualFingerprint.product_id,
                    ProductVisualFingerprint.product_name,
                    ProductVisualFingerprint.brand_id,
                    ProductVisualFingerprint.brand_name,
                    ProductVisualFingerprint.category,
                    ProductVisualFingerprint.image_url,
                    ProductVisualFingerprint.image_role,
                    ProductVisualFingerprint.content_sha256,
                    ProductVisualFingerprint.perceptual_hashes,
                    ProductVisualFingerprint.detail_url,
                    ProductVisualFingerprint.primary_image_url,
                    ProductVisualFingerprint.image_urls_json,
                    ProductVisualFingerprint.description,
                    ProductVisualFingerprint.rental_price,
                    ProductVisualFingerprint.sale_price,
                )
                .filter(ProductVisualFingerprint.is_active.is_(True))
                .order_by(
                    ProductVisualFingerprint.product_id,
                    ProductVisualFingerprint.image_url,
                )
                .yield_per(batch_size)
                .execution_options(stream_results=True)
            )
            entries: List[CatalogFingerprintEntry] = []
            by_sha: Dict[str, List[CatalogFingerprintEntry]] = {}
            products_by_id: Dict[str, CatalogProductMetadata] = {}
            for row in rows:
                hashes = _decode_hashes(row.perceptual_hashes)
                if not hashes:
                    continue
                product_id = str(row.product_id)
                product = products_by_id.get(product_id)
                if product is None:
                    try:
                        image_urls = tuple(json.loads(row.image_urls_json or "[]"))
                    except (TypeError, json.JSONDecodeError):
                        image_urls = ()
                    product = CatalogProductMetadata(
                        product_id=product_id,
                        product_name=row.product_name,
                        brand_id=str(row.brand_id) if row.brand_id is not None else None,
                        brand_name=row.brand_name,
                        category=row.category,
                        detail_url=row.detail_url,
                        primary_image_url=row.primary_image_url,
                        image_urls=image_urls,
                        description=row.description or "",
                        rental_price=row.rental_price,
                        sale_price=row.sale_price,
                    )
                    products_by_id[product_id] = product
                entry = CatalogFingerprintEntry(
                    product=product,
                    image_url=row.image_url,
                    image_role=row.image_role,
                    content_sha256=row.content_sha256,
                    perceptual_hashes=hashes,
                )
                entries.append(entry)
                by_sha.setdefault(entry.content_sha256, []).append(entry)
                if len(entries) % 100 == 0:
                    rss = process_rss_mb()
                    if rss is not None and rss >= settings.CATALOG_FINGERPRINT_MAX_RSS_MB:
                        with self._lock:
                            self._memory_limited = True
                            self._loaded = False
                        logger.warning(
                            "[CatalogFingerprint:MemoryLimit] images=%d rss=%.1fMiB limit=%dMiB; embedding fallback active",
                            len(entries), rss, settings.CATALOG_FINGERPRINT_MAX_RSS_MB,
                        )
                        return 0
                if len(entries) % log_interval == 0:
                    logger.info(
                        "[CatalogFingerprint:CacheProgress] images=%d products=%d sha=%d rss=%s",
                        len(entries),
                        len(products_by_id),
                        len(by_sha),
                        _rss_label(),
                    )

            with self._lock:
                self._entries = tuple(entries)
                self._by_sha = {key: tuple(value) for key, value in by_sha.items()}
                self._products_by_id = products_by_id
                self._rank_cache.clear()
                self._loaded = True
                self._memory_limited = False
            logger.info(
                "[CatalogFingerprint:CacheDone] images=%d products=%d sha=%d "
                "elapsed=%.2fs rss=%s",
                len(entries),
                len(products_by_id),
                len(by_sha),
                time.perf_counter() - started,
                _rss_label(),
            )
            return len(entries)
        finally:
            session.close()

    def invalidate(self) -> None:
        with self._lock:
            self._entries = ()
            self._by_sha = {}
            self._products_by_id = {}
            self._loaded = False
            self._rank_cache.clear()

    def reuse_product_strings(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Share immutable metadata with recall without substituting stale data."""
        fields = (
            ("product_id", "product_id"), ("name", "product_name"),
            ("brand_id", "brand_id"), ("brand_name", "brand_name"),
            ("brand", "brand_name"), ("category", "category"),
            ("detail_url", "detail_url"), ("primary_image_url", "primary_image_url"),
            ("description", "description"),
        )
        with self._lock:
            product = self._products_by_id.get(payload.get("product_id")) if self._loaded else None
            if product is not None:
                for key, attribute in fields:
                    value = getattr(product, attribute)
                    if isinstance(value, str) and payload.get(key) == value:
                        payload[key] = value
        return payload

    def reload_low_memory(self) -> int:
        """Drop the previous snapshot before rebuilding it on small instances."""
        with self._lock:
            self._reloading = True
            self._memory_limited = False
        try:
            self.invalidate()
            gc.collect()
            return self.warm_cache()
        finally:
            with self._lock:
                self._reloading = False

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "loaded": self._loaded,
                "reloading": self._reloading,
                "memory_limited": self._memory_limited,
                "fingerprint_count": len(self._entries),
                "product_count": len(self._products_by_id),
                "sha_count": len(self._by_sha),
                "rank_cache_entries": len(self._rank_cache),
            }

    @staticmethod
    def _products(entries: Sequence[CatalogFingerprintEntry]) -> Tuple[Dict[str, Any], ...]:
        products: List[Dict[str, Any]] = []
        seen = set()
        for entry in entries:
            if entry.product_id in seen:
                continue
            seen.add(entry.product_id)
            products.append(entry.as_product())
        return tuple(products)

    def _rank_image(
        self,
        image_bytes: bytes,
        entries: Sequence[CatalogFingerprintEntry],
    ) -> Tuple[Tuple[int, int, CatalogFingerprintEntry], ...]:
        """Rank one best catalog image per product and cache the request result."""
        cache_key = hashlib.sha256(image_bytes).hexdigest()
        with self._lock:
            cached = self._rank_cache.get(cache_key)
            if cached is not None:
                self._rank_cache.move_to_end(cache_key)
                return cached

        query_hashes = build_perceptual_hashes(image_bytes)
        best_by_product: Dict[str, Tuple[int, int, CatalogFingerprintEntry]] = {}
        for entry in entries:
            distance, matched_regions = regional_hash_match_stats(
                query_hashes,
                entry.perceptual_hashes,
                max_distance=settings.CATALOG_FINGERPRINT_STRONG_DISTANCE,
            )
            current = best_by_product.get(entry.product_id)
            if current is None or (distance, -matched_regions) < (current[0], -current[1]):
                best_by_product[entry.product_id] = (distance, matched_regions, entry)

        ranked = tuple(
            sorted(best_by_product.values(), key=lambda item: (item[0], -item[1], item[2].product_id))
        )
        with self._lock:
            self._rank_cache[cache_key] = ranked
            self._rank_cache.move_to_end(cache_key)
            cache_size = max(0, int(settings.CATALOG_FINGERPRINT_RANK_CACHE_SIZE))
            while len(self._rank_cache) > cache_size:
                self._rank_cache.popitem(last=False)
        return ranked

    def recall_image(
        self,
        image_bytes: bytes,
        *,
        top_k: Optional[int] = None,
    ) -> Tuple[CatalogFingerprintCandidate, ...]:
        """Return weak catalog candidates without promoting them to identities."""
        if not settings.ENABLE_CATALOG_FINGERPRINT or self._reloading or self._memory_limited:
            return ()
        if not self._loaded:
            self.warm_cache()
        with self._lock:
            entries = self._entries
        if not entries:
            return ()
        try:
            ranked = self._rank_image(image_bytes, entries)
        except Exception as exc:
            log_agent_event(
                logger, "tool_result", "catalog_fingerprint_recall_failed",
                level=logging.WARNING, tool="catalog_fingerprint",
                result_status="failed", reason=type(exc).__name__,
            )
            return ()

        limit = max(1, top_k or settings.CATALOG_FINGERPRINT_RECALL_TOP_K)
        candidates: List[CatalogFingerprintCandidate] = []
        for distance, matched_regions, entry in ranked:
            if distance > settings.CATALOG_FINGERPRINT_RECALL_DISTANCE:
                break
            product = entry.as_product()
            product["fingerprint_image_url"] = entry.image_url
            product["catalog_recall_distance"] = distance
            product["catalog_recall_regions"] = matched_regions
            candidates.append(
                CatalogFingerprintCandidate(
                    product=product,
                    distance=distance,
                    matched_regions=matched_regions,
                    matched_image_url=entry.image_url,
                )
            )
            if len(candidates) >= limit:
                break

        if candidates:
            log_agent_event(
                logger, "tool_result", "catalog_fingerprint_recall_completed",
                tool="catalog_fingerprint",
                result_status="success", candidates=len(candidates),
                product_id=candidates[0].product.get("product_id"),
                distance=candidates[0].distance,
            )
        return tuple(candidates)

    def match_image(self, image_bytes: bytes) -> Optional[CatalogFingerprintMatch]:
        if not settings.ENABLE_CATALOG_FINGERPRINT or self._reloading or self._memory_limited:
            return None
        if not self._loaded:
            self.warm_cache()

        content_sha = hashlib.sha256(image_bytes).hexdigest()
        with self._lock:
            exact_entries = self._by_sha.get(content_sha, ())
            entries = self._entries

        if exact_entries:
            products = self._products(exact_entries)
            if products:
                return CatalogFingerprintMatch(
                    product=products[0],
                    related_products=products[1:],
                    distance=0,
                    exact_bytes=True,
                    evidence_source="exact_image_bytes",
                )

        if not entries:
            return None

        try:
            ranked = self._rank_image(image_bytes, entries)
        except Exception as exc:
            log_agent_event(
                logger, "tool_result", "catalog_fingerprint_query_failed",
                level=logging.WARNING, tool="catalog_fingerprint",
                result_status="failed", reason=type(exc).__name__,
            )
            return None
        if not ranked:
            return None
        best_distance = ranked[0][0]
        best_region_matches = ranked[0][1]
        runner_distance = ranked[1][0] if len(ranked) > 1 else 128
        verified = (
            (
                best_distance <= settings.CATALOG_FINGERPRINT_STRONG_DISTANCE
                and (
                    best_region_matches >= 2
                    or runner_distance - best_distance >= settings.CATALOG_FINGERPRINT_MIN_MARGIN
                )
            )
            or (
                best_distance <= settings.CATALOG_FINGERPRINT_MAX_DISTANCE
                and best_region_matches >= 3
                and runner_distance - best_distance >= settings.CATALOG_FINGERPRINT_MIN_MARGIN
            )
        )
        if not verified:
            log_agent_event(
                logger, "tool_result", "catalog_fingerprint_not_matched",
                tool="catalog_fingerprint", result_status="not_matched",
                distance=best_distance, matched_regions=best_region_matches,
                candidates=len(entries),
            )
            return None

        winning_entries = [
            entry
            for distance, _matched_regions, entry in ranked
            if distance <= best_distance + 1
        ]
        products = self._products(winning_entries)
        if not products:
            return None
        log_agent_event(
            logger, "tool_result", "catalog_fingerprint_candidate_found",
            tool="catalog_fingerprint", result_status="candidate",
            product_id=products[0].get("product_id"), distance=best_distance,
            matched_regions=best_region_matches,
        )
        return CatalogFingerprintMatch(
            product=products[0],
            related_products=products[1:],
            distance=best_distance,
            exact_bytes=False,
            evidence_source="regional_perceptual_match",
            matched_regions=best_region_matches,
        )


catalog_fingerprint_service = CatalogFingerprintService()
