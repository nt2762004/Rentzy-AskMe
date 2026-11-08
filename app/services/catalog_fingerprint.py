"""Fast catalog-first image identity lookup backed by PostgreSQL fingerprints."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
from collections import OrderedDict
from threading import RLock
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.core.config import settings
from app.db.postgres import SessionLocal
from app.models.product_visual_fingerprint import ProductVisualFingerprint
from app.services.visual_fingerprint import (
    FINGERPRINT_VERSION,
    build_perceptual_hashes,
    regional_hash_match_stats,
)


logger = logging.getLogger(__name__)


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


@dataclass(frozen=True)
class CatalogFingerprintEntry:
    product_id: str
    product_name: str
    brand_id: Optional[str]
    brand_name: Optional[str]
    category: Optional[str]
    image_url: str
    image_role: str
    content_sha256: str
    perceptual_hashes: Tuple[int, ...]
    detail_url: Optional[str]
    primary_image_url: Optional[str]
    image_urls: Tuple[str, ...]
    description: str
    rental_price: Optional[int]
    sale_price: Optional[int]

    def as_product(self) -> Dict[str, Any]:
        return {
            "product_id": self.product_id,
            "name": self.product_name,
            "brand_id": self.brand_id,
            "brand_name": self.brand_name,
            "brand": self.brand_name,
            "category": self.category,
            "description": self.description,
            "primary_image_url": self.primary_image_url or self.image_url,
            "image_urls": list(self.image_urls),
            "detail_url": self.detail_url,
            "rental_price": self.rental_price,
            "sale_price": self.sale_price,
        }


@dataclass(frozen=True)
class CatalogFingerprintMatch:
    product: Dict[str, Any]
    related_products: Tuple[Dict[str, Any], ...]
    distance: int
    exact_bytes: bool
    evidence_source: str
    matched_regions: int = 0


@dataclass(frozen=True)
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
        self._loaded = False
        self._lock = RLock()
        self._rank_cache: "OrderedDict[str, Tuple[Tuple[int, int, CatalogFingerprintEntry], ...]]" = OrderedDict()

    def warm_cache(self) -> int:
        """Load the durable fingerprint snapshot into process memory."""
        session = SessionLocal()
        try:
            rows = (
                session.query(ProductVisualFingerprint)
                .filter(ProductVisualFingerprint.is_active.is_(True))
                .all()
            )
            entries: List[CatalogFingerprintEntry] = []
            by_sha: Dict[str, List[CatalogFingerprintEntry]] = {}
            for row in rows:
                hashes = _decode_hashes(row.perceptual_hashes)
                if not hashes:
                    continue
                try:
                    image_urls = tuple(json.loads(row.image_urls_json or "[]"))
                except (TypeError, json.JSONDecodeError):
                    image_urls = ()
                entry = CatalogFingerprintEntry(
                    product_id=str(row.product_id),
                    product_name=row.product_name,
                    brand_id=str(row.brand_id) if row.brand_id is not None else None,
                    brand_name=row.brand_name,
                    category=row.category,
                    image_url=row.image_url,
                    image_role=row.image_role,
                    content_sha256=row.content_sha256,
                    perceptual_hashes=hashes,
                    detail_url=row.detail_url,
                    primary_image_url=row.primary_image_url,
                    image_urls=image_urls,
                    description=row.description or "",
                    rental_price=row.rental_price,
                    sale_price=row.sale_price,
                )
                entries.append(entry)
                by_sha.setdefault(entry.content_sha256, []).append(entry)

            with self._lock:
                self._entries = tuple(entries)
                self._by_sha = {key: tuple(value) for key, value in by_sha.items()}
                self._rank_cache.clear()
                self._loaded = True
            logger.info("[CatalogFingerprint:Cache] Đã nạp %d fingerprint ảnh catalog", len(entries))
            return len(entries)
        finally:
            session.close()

    def invalidate(self) -> None:
        with self._lock:
            self._loaded = False
            self._rank_cache.clear()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            product_count = len({entry.product_id for entry in self._entries})
            return {
                "loaded": self._loaded,
                "fingerprint_count": len(self._entries),
                "product_count": product_count,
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
            while len(self._rank_cache) > 8:
                self._rank_cache.popitem(last=False)
        return ranked

    def recall_image(
        self,
        image_bytes: bytes,
        *,
        top_k: Optional[int] = None,
    ) -> Tuple[CatalogFingerprintCandidate, ...]:
        """Return weak catalog candidates without promoting them to identities."""
        if not settings.ENABLE_CATALOG_FINGERPRINT:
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
            logger.warning("[CatalogFingerprint:RecallError] Khong the tao recall shortlist: %s", exc)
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
            logger.info(
                "  ├── [CatalogFingerprint:Recall] Top=%s",
                [
                    {
                        "product": candidate.product.get("product_id"),
                        "brand": candidate.product.get("brand_name"),
                        "distance": candidate.distance,
                        "regions": candidate.matched_regions,
                    }
                    for candidate in candidates[:6]
                ],
            )
        return tuple(candidates)

    def match_image(self, image_bytes: bytes) -> Optional[CatalogFingerprintMatch]:
        if not settings.ENABLE_CATALOG_FINGERPRINT:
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
            logger.warning("[CatalogFingerprint:QueryError] Không thể tạo perceptual hash: %s", exc)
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
            logger.info(
                "  ├── [CatalogFingerprint:Rejected] Best=%d Regions=%d RunnerUp=%d Entries=%d",
                best_distance,
                best_region_matches,
                runner_distance,
                len(entries),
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
        logger.info(
            "  ├── [CatalogFingerprint:Matched] Product=%s Brand=%s Distance=%d Regions=%d RunnerUp=%d",
            products[0].get("product_id"),
            products[0].get("brand_name"),
            best_distance,
            best_region_matches,
            runner_distance,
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
