"""Incremental Rentzy catalog-to-fingerprint synchronization."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import time
from threading import Lock
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
import uuid

import httpx
from PIL import Image
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.core.runtime_memory import process_rss_mb
from app.db.postgres import SessionLocal, engine
from app.models.product_visual_fingerprint import ProductVisualFingerprint
from app.services.catalog_fingerprint import (
    catalog_fingerprint_service,
    encode_hashes,
    fingerprint_version,
)
from app.services.rentzy_catalog import rentzy_catalog_service
from app.services.sync_coordinator import sync_coordinator
from app.services.visual_fingerprint import FINGERPRINT_VERSION, build_perceptual_hashes


logger = logging.getLogger(__name__)


def _rss_label() -> str:
    rss = process_rss_mb()
    return f"{rss:.1f}MiB" if rss is not None else "unavailable"


class CatalogSyncService:
    _METADATA_FIELDS = (
        "product_name", "brand_id", "brand_name", "category", "image_role",
        "detail_url", "primary_image_url", "image_urls_json", "description",
        "rental_price", "sale_price", "source_updated_at",
    )

    @classmethod
    def _metadata_signature(cls, values: Dict[str, Any]) -> str:
        payload = {field: values.get(field) for field in cls._METADATA_FIELDS}
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()

    def __init__(self) -> None:
        self._lock = Lock()
        self._status_lock = Lock()
        self._phase_started = time.perf_counter()
        self._status: Dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "products_total": 0,
            "products_processed": 0,
            "products_enrichment_total": 0,
            "catalog_pages_processed": 0,
            "images_total": 0,
            "images_processed": 0,
            "images_skipped": 0,
            "images_succeeded": 0,
            "images_failed": 0,
            "failure_samples": [],
            "database_batches_total": 0,
            "database_batches_processed": 0,
            "last_started_at": None,
            "last_finished_at": None,
            "last_result": None,
            "last_error": None,
            "phase_durations_seconds": {},
            "phase_started_at": None,
            "rss_mb": process_rss_mb(),
        }

    def status(self) -> Dict[str, Any]:
        with self._status_lock:
            snapshot = dict(self._status)
        return {**snapshot, "cache": catalog_fingerprint_service.status()}

    def _update_status(self, **values: Any) -> None:
        with self._status_lock:
            phase = values.get("phase")
            if phase and phase != self._status.get("phase"):
                now = time.perf_counter()
                durations = dict(self._status.get("phase_durations_seconds") or {})
                previous = self._status.get("phase")
                if previous and previous != "idle":
                    durations[previous] = round(
                        durations.get(previous, 0.0) + now - self._phase_started, 2
                    )
                values.setdefault("phase_durations_seconds", durations)
                values.setdefault("phase_started_at", datetime.now(timezone.utc).isoformat())
                values.setdefault("rss_mb", process_rss_mb())
                self._phase_started = now
            self._status.update(values)

    @staticmethod
    def _chunks(items: List[Any], size: int) -> Iterable[List[Any]]:
        for offset in range(0, len(items), max(1, size)):
            yield items[offset:offset + max(1, size)]

    def _load_existing_state(
        self,
    ) -> Tuple[
        Dict[Tuple[str, str], str],
        Set[Tuple[str, str]],
        Set[Tuple[str, str]],
        Dict[Tuple[str, str], Optional[str]],
        Dict[Tuple[str, str], str],
    ]:
        """Load lightweight row state once, without hydrating ORM entities."""
        session = SessionLocal()
        try:
            rows = session.query(
                ProductVisualFingerprint.id,
                ProductVisualFingerprint.product_id,
                ProductVisualFingerprint.image_url,
                ProductVisualFingerprint.perceptual_hashes,
                ProductVisualFingerprint.source_updated_at,
                ProductVisualFingerprint.is_active,
                *(getattr(ProductVisualFingerprint, field) for field in self._METADATA_FIELDS),
            ).yield_per(500)
            existing_ids: Dict[Tuple[str, str], str] = {}
            current_keys: Set[Tuple[str, str]] = set()
            source_versions: Dict[Tuple[str, str], Optional[str]] = {}
            metadata_signatures: Dict[Tuple[str, str], str] = {}
            inactive_keys: Set[Tuple[str, str]] = set()
            for row in rows:
                row_id, product_id, image_url, hashes, source_updated_at, is_active = row[:6]
                key = (str(product_id), image_url)
                existing_ids[key] = str(row_id)
                source_versions[key] = source_updated_at
                if fingerprint_version(hashes) >= FINGERPRINT_VERSION:
                    current_keys.add(key)
                if not is_active:
                    inactive_keys.add(key)
                if not source_updated_at:
                    metadata_signatures[key] = self._metadata_signature(
                        dict(zip(self._METADATA_FIELDS, row[6:]))
                    )
            return existing_ids, current_keys, source_versions, metadata_signatures, inactive_keys
        finally:
            session.close()

    @staticmethod
    def _metadata_mapping(
        product: Dict[str, Any],
        image_url: str,
        role: str,
    ) -> Dict[str, Any]:
        return {
            "product_id": str(product.get("product_id")),
            "product_name": str(product.get("name") or f"Sản phẩm {product.get('product_id')}"),
            "brand_id": str(product.get("brand_id")) if product.get("brand_id") is not None else None,
            "brand_name": product.get("brand_name") or product.get("brand"),
            "category": product.get("category"),
            "image_url": image_url,
            "image_role": role,
            "detail_url": product.get("detail_url"),
            "primary_image_url": product.get("primary_image_url"),
            "image_urls_json": json.dumps(product.get("image_urls") or [], ensure_ascii=False),
            "description": product.get("description") or "",
            "rental_price": product.get("rental_price"),
            "sale_price": product.get("sale_price"),
            "source_updated_at": str(product.get("source_updated_at") or "") or None,
            "is_active": True,
            "synced_at": datetime.now(timezone.utc),
        }

    def _persist_batch(
        self,
        batch: List[Tuple[Dict[str, Any], str, str]],
        downloaded: Dict[Tuple[str, str], Dict[str, Any]],
        existing_ids: Dict[Tuple[str, str], str],
    ) -> Tuple[int, int]:
        """Persist one idempotent batch without hydrating thousands of ORM rows."""
        inserts: List[Dict[str, Any]] = []
        updates: List[Dict[str, Any]] = []
        for product, image_url, role in batch:
            key = (str(product.get("product_id")), image_url)
            fingerprint = downloaded.get(key)
            mapping = self._metadata_mapping(product, image_url, role)
            row_id = existing_ids.get(key)
            if row_id:
                mapping["id"] = row_id
                if fingerprint:
                    mapping["content_sha256"] = fingerprint["sha256"]
                    mapping["perceptual_hashes"] = fingerprint["hashes"]
                updates.append(mapping)
            elif fingerprint:
                mapping.update({
                    "id": str(uuid.uuid4()),
                    "content_sha256": fingerprint["sha256"],
                    "perceptual_hashes": fingerprint["hashes"],
                })
                inserts.append(mapping)

        last_error: Optional[Exception] = None
        for attempt in range(settings.CATALOG_DB_RETRY_ATTEMPTS):
            session = SessionLocal()
            batch_started = time.perf_counter()
            try:
                if inserts:
                    session.bulk_insert_mappings(ProductVisualFingerprint, inserts, render_nulls=True)
                if updates:
                    session.bulk_update_mappings(ProductVisualFingerprint, updates)
                session.commit()
                logger.debug(
                    "[CatalogSync:DBBatch] Rows=%d Inserted=%d Updated=%d Duration=%.2fs",
                    len(batch),
                    len(inserts),
                    len(updates),
                    time.perf_counter() - batch_started,
                )
                return len(inserts), len(updates)
            except OperationalError as exc:
                session.rollback()
                last_error = exc
                engine.dispose()
                if attempt + 1 >= settings.CATALOG_DB_RETRY_ATTEMPTS:
                    raise
                delay = min(8.0, 0.75 * (2 ** attempt))
                logger.warning(
                    "[CatalogSync:DBRetry] Rows=%d Error=%s; thử lại %d/%d sau %.2fs",
                    len(batch),
                    str(exc).splitlines()[0],
                    attempt + 2,
                    settings.CATALOG_DB_RETRY_ATTEMPTS,
                    delay,
                )
                time.sleep(delay)
            finally:
                session.close()
        raise RuntimeError(f"Không thể lưu catalog batch: {last_error}")

    def _deactivate_missing(self, seen_keys: Set[Tuple[str, str]]) -> int:
        """Deactivate stale rows only after every catalog batch succeeded."""
        session = SessionLocal()
        try:
            active_rows = session.query(
                ProductVisualFingerprint.id,
                ProductVisualFingerprint.product_id,
                ProductVisualFingerprint.image_url,
            ).filter(ProductVisualFingerprint.is_active.is_(True)).all()
            stale_ids = [
                row_id
                for row_id, product_id, image_url in active_rows
                if (str(product_id), image_url) not in seen_keys
            ]
        finally:
            session.close()

        deactivated = 0
        for id_batch in self._chunks(stale_ids, settings.CATALOG_DB_BATCH_SIZE):
            for attempt in range(settings.CATALOG_DB_RETRY_ATTEMPTS):
                write_session = SessionLocal()
                try:
                    count = (
                        write_session.query(ProductVisualFingerprint)
                        .filter(ProductVisualFingerprint.id.in_(id_batch))
                        .update({ProductVisualFingerprint.is_active: False}, synchronize_session=False)
                    )
                    write_session.commit()
                    deactivated += int(count or 0)
                    break
                except OperationalError:
                    write_session.rollback()
                    engine.dispose()
                    if attempt + 1 >= settings.CATALOG_DB_RETRY_ATTEMPTS:
                        raise
                    time.sleep(min(8.0, 0.75 * (2 ** attempt)))
                finally:
                    write_session.close()
        return deactivated

    @staticmethod
    def _image_jobs(products: List[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], str, str]]:
        jobs: List[Tuple[Dict[str, Any], str, str]] = []
        seen = set()
        for product in products:
            primary = product.get("primary_image_url")
            urls = [(primary, "primary")]
            urls.extend((url, "alternate") for url in (product.get("image_urls") or []))
            for url, role in urls:
                if not url or not str(url).startswith("http"):
                    continue
                key = (str(product.get("product_id")), str(url))
                if key in seen:
                    continue
                seen.add(key)
                jobs.append((product, str(url), role))
        return jobs

    @staticmethod
    def _download_fingerprint(
        client: httpx.Client,
        job: Tuple[Dict[str, Any], str, str],
    ) -> Tuple[Tuple[str, str], Optional[Dict[str, Any]], Optional[str]]:
        product, image_url, role = job
        key = (str(product.get("product_id")), image_url)
        try:
            with client.stream("GET", image_url) as response:
                if response.status_code != 200:
                    return key, None, f"HTTP {response.status_code}"
                image_data = bytearray()
                for chunk in response.iter_bytes():
                    image_data.extend(chunk)
                    if len(image_data) > settings.CATALOG_SYNC_MAX_IMAGE_BYTES:
                        return key, None, "image_too_large"
            if len(image_data) < 500:
                return key, None, "image_too_small"
            image_bytes = bytes(image_data)
            with Image.open(io.BytesIO(image_bytes)) as image:
                if image.width * image.height > settings.CATALOG_SYNC_MAX_IMAGE_PIXELS:
                    return key, None, "image_too_many_pixels"
            hashes = build_perceptual_hashes(image_bytes)
            return key, {
                "sha256": hashlib.sha256(image_bytes).hexdigest(),
                "hashes": encode_hashes(hashes),
                "role": role,
            }, None
        except Exception as exc:
            return key, None, str(exc)

    @staticmethod
    def _apply_metadata(row: ProductVisualFingerprint, product: Dict[str, Any], role: str) -> None:
        row.product_name = str(product.get("name") or f"Sản phẩm {product.get('product_id')}")
        row.brand_id = str(product.get("brand_id")) if product.get("brand_id") is not None else None
        row.brand_name = product.get("brand_name") or product.get("brand")
        row.category = product.get("category")
        row.image_role = role
        row.detail_url = product.get("detail_url")
        row.primary_image_url = product.get("primary_image_url")
        row.image_urls_json = json.dumps(product.get("image_urls") or [], ensure_ascii=False)
        row.description = product.get("description") or ""
        row.rental_price = product.get("rental_price")
        row.sale_price = product.get("sale_price")
        row.source_updated_at = str(product.get("source_updated_at") or "") or None
        row.is_active = True
        row.synced_at = datetime.now(timezone.utc)

    def sync_catalog(
        self,
        *,
        force_refresh: bool = False,
        max_products: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not self._lock.acquire(blocking=False):
            return {"success": False, "reason": "sync_already_running", **self.status()}
        if not sync_coordinator.claim("catalog"):
            self._lock.release()
            return {"success": False, "reason": "other_sync_running", "active_sync": sync_coordinator.active()}

        started_at = datetime.now(timezone.utc)
        self._update_status(
            running=True,
            phase="catalog_listing",
            products_total=0,
            products_processed=0,
            products_enrichment_total=0,
            catalog_pages_processed=0,
            images_total=0,
            images_processed=0,
            images_skipped=0,
            images_succeeded=0,
            images_failed=0,
            failure_samples=[],
            database_batches_total=0,
            database_batches_processed=0,
            last_started_at=started_at.isoformat(),
            last_error=None,
            phase_durations_seconds={},
        )
        try:
            products = rentzy_catalog_service.list_all_products(
                progress_callback=lambda page, count, total: self._update_status(
                    catalog_pages_processed=page,
                    products_processed=count,
                    products_total=total or 0,
                    rss_mb=process_rss_mb(),
                )
            )
            if max_products is not None:
                products = products[:max(0, max_products)]
            if not products:
                raise RuntimeError("Rentzy API không trả về sản phẩm; giữ nguyên fingerprint snapshot cũ")
            self._update_status(
                phase="product_enrichment",
                products_total=len(products),
            )

            # Keep all API/image work outside a database transaction. Render
            # PostgreSQL may close an SSL connection that sits idle for the
            # duration of a full catalog download.
            existing_ids, current_keys, source_versions, metadata_signatures, inactive_keys = self._load_existing_state()
            existing_product_ids = {key[0] for key in existing_ids}

            products_to_enrich = [
                product for product in products
                if not product.get("image_urls")
                and (force_refresh or str(product.get("product_id")) not in existing_product_ids)
            ]
            self._update_status(products_enrichment_total=len(products_to_enrich))
            if products_to_enrich:
                worker_count = max(1, settings.CATALOG_SYNC_MAX_WORKERS)
                limits = httpx.Limits(
                    max_connections=worker_count,
                    max_keepalive_connections=worker_count,
                )
                with httpx.Client(timeout=rentzy_catalog_service.timeout, limits=limits) as client:
                    with ThreadPoolExecutor(max_workers=worker_count) as executor:
                        for offset in range(0, len(products_to_enrich), 16):
                            batch = products_to_enrich[offset:offset + 16]
                            details = executor.map(
                                lambda product: rentzy_catalog_service.get_product_by_id(
                                    product.get("product_id"), client=client,
                                ),
                                batch,
                            )
                            for index, (product, detail) in enumerate(zip(batch, details), start=offset + 1):
                                if detail:
                                    product["image_urls"] = detail.get("image_urls") or []
                                    product["primary_image_url"] = detail.get("primary_image_url") or product.get("primary_image_url")
                                    product["description"] = detail.get("description") or product.get("description")
                                    product["brand_id"] = detail.get("brand_id") or product.get("brand_id")
                                    product["brand_name"] = detail.get("brand_name") or product.get("brand_name")
                                    product["brand"] = detail.get("brand") or product.get("brand")
                                    product["category"] = detail.get("category") or product.get("category")
                                self._update_status(products_processed=index)

            self._update_status(phase="image_fingerprinting", products_processed=len(products))
            jobs = self._image_jobs(products)
            jobs_to_fetch = [
                job for job in jobs
                if force_refresh or (str(job[0].get("product_id")), job[1]) not in current_keys
            ]
            skipped_images = len(jobs) - len(jobs_to_fetch)
            self._update_status(
                images_total=len(jobs),
                images_processed=skipped_images,
                images_skipped=skipped_images,
            )

            seen_keys: Set[Tuple[str, str]] = {
                (str(product.get("product_id")), image_url)
                for product, image_url, _role in jobs
            }
            metadata_changed_keys = set()
            for product, image_url, role in jobs:
                key = (str(product.get("product_id")), image_url)
                if key not in existing_ids:
                    continue
                source_version = product.get("source_updated_at")
                if source_version:
                    changed = str(source_version) != str(source_versions.get(key) or "")
                else:
                    changed = self._metadata_signature(
                        self._metadata_mapping(product, image_url, role)
                    ) != metadata_signatures.get(key)
                if changed or key in inactive_keys:
                    metadata_changed_keys.add(key)
            fetch_keys = {
                (str(job[0].get("product_id")), job[1]) for job in jobs_to_fetch
            }
            metadata_jobs = [
                job for job in jobs
                if (str(job[0].get("product_id")), job[1]) in metadata_changed_keys
                and (str(job[0].get("product_id")), job[1]) not in fetch_keys
            ]
            errors: List[Dict[str, str]] = []
            error_counts: Counter[str] = Counter()
            succeeded = 0
            inserted = 0
            updated = 0
            batch_index = 0
            image_batch_size = max(1, min(int(settings.CATALOG_DB_BATCH_SIZE), 16))
            planned_batches = (
                (len(jobs_to_fetch) + image_batch_size - 1) // image_batch_size
                + (len(metadata_jobs) + settings.CATALOG_DB_BATCH_SIZE - 1) // settings.CATALOG_DB_BATCH_SIZE
            )
            self._update_status(database_batches_total=planned_batches)
            image_started = time.perf_counter()
            if jobs_to_fetch:
                rss_before_images = process_rss_mb()
                worker_count = max(1, settings.CATALOG_SYNC_MAX_WORKERS)
                if rss_before_images is not None and rss_before_images >= 420:
                    worker_count = 1
                limits = httpx.Limits(
                    max_connections=max(2, worker_count),
                    max_keepalive_connections=max(2, worker_count),
                )
                with httpx.Client(timeout=15.0, follow_redirects=True, limits=limits) as client:
                    with ThreadPoolExecutor(max_workers=worker_count) as executor:
                        for offset in range(0, len(jobs_to_fetch), image_batch_size):
                            batch = jobs_to_fetch[offset:offset + image_batch_size]
                            downloaded: Dict[Tuple[str, str], Dict[str, Any]] = {}
                            persist_jobs = []
                            for job, (key, result, error) in zip(
                                batch,
                                executor.map(
                                    lambda item: self._download_fingerprint(client, item),
                                    batch,
                                ),
                            ):
                                if result:
                                    downloaded[key] = result
                                    persist_jobs.append(job)
                                    succeeded += 1
                                else:
                                    error_counts[error or "unknown"] += 1
                                    if len(errors) < settings.CATALOG_SYNC_ERROR_LOG_LIMIT:
                                        errors.append({"product_id": key[0], "image_url": key[1], "error": error or "unknown"})
                                    if key in metadata_changed_keys:
                                        persist_jobs.append(job)
                            if persist_jobs:
                                batch_inserted, batch_updated = self._persist_batch(
                                    persist_jobs, downloaded, existing_ids,
                                )
                                inserted += batch_inserted
                                updated += batch_updated
                            batch_index += 1
                            processed = skipped_images + offset + len(batch)
                            self._update_status(
                                images_processed=processed,
                                images_succeeded=succeeded,
                                images_failed=sum(error_counts.values()),
                                failure_samples=list(errors),
                                database_batches_processed=batch_index,
                                rss_mb=process_rss_mb(),
                            )
                            if batch_index % max(1, settings.CATALOG_SYNC_DB_LOG_INTERVAL) == 0 or processed == len(jobs):
                                logger.info(
                                    "[CatalogSync:Batch] images=%d/%d saved=%d failed=%d skipped=%d rss=%s elapsed=%.1fs",
                                    processed, len(jobs), succeeded, sum(error_counts.values()),
                                    skipped_images, _rss_label(), time.perf_counter() - image_started,
                                )

            self._update_status(
                phase="database_update",
                images_processed=len(jobs),
                images_succeeded=succeeded,
                images_failed=sum(error_counts.values()),
            )
            for batch in self._chunks(metadata_jobs, settings.CATALOG_DB_BATCH_SIZE):
                batch_started = time.perf_counter()
                batch_inserted, batch_updated = self._persist_batch(batch, {}, existing_ids)
                inserted += batch_inserted
                updated += batch_updated
                batch_index += 1
                self._update_status(database_batches_processed=batch_index)
                logger.info(
                    "[CatalogSync:Metadata] batch=%d/%d updated=%d rss=%s elapsed=%.1fs",
                    batch_index, planned_batches, updated, _rss_label(),
                    time.perf_counter() - batch_started,
                )

            deactivated = self._deactivate_missing(seen_keys) if max_products is None else 0

            changed = bool(inserted or updated or deactivated)
            cache_status = catalog_fingerprint_service.status()
            reload_cache = changed or (
                not cache_status.get("loaded") and not cache_status.get("memory_limited")
            )
            if reload_cache:
                self._update_status(phase="cache_reload")
                cache_count = catalog_fingerprint_service.reload_low_memory()
            else:
                cache_count = int(cache_status.get("fingerprint_count") or 0)
                logger.info("[CatalogSync:CacheSkipped] unchanged=true")
            result = {
                "success": True,
                "products_seen": len(products),
                "images_seen": len(jobs),
                "images_downloaded": succeeded,
                "inserted": inserted,
                "updated": updated,
                "deactivated": deactivated,
                "failed_images": sum(error_counts.values()),
                "failure_samples": errors[:10],
                "failure_summary": dict(error_counts),
                "cache_fingerprints": cache_count,
                "cache_reloaded": reload_cache and cache_count > 0,
            }
            self._update_status(phase="complete", last_result=result)
            logger.info(
                "[CatalogSync:Done] products=%d images=%d downloaded=%d skipped=%d failed=%d inserted=%d updated=%d deactivated=%d cache=%d rss=%s elapsed=%.1fs",
                len(products), len(jobs), succeeded, skipped_images,
                sum(error_counts.values()), inserted, updated, deactivated,
                cache_count, _rss_label(), (datetime.now(timezone.utc) - started_at).total_seconds(),
            )
            return result
        except Exception as exc:
            self._update_status(phase="error", last_error=str(exc))
            logger.exception("[CatalogSync:Error] %s", exc)
            return {"success": False, "error": str(exc)}
        finally:
            self._update_status(
                running=False,
                last_finished_at=datetime.now(timezone.utc).isoformat(),
            )
            self._lock.release()
            sync_coordinator.release("catalog")


catalog_sync_service = CatalogSyncService()
