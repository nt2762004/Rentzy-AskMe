"""Incremental Rentzy catalog-to-fingerprint synchronization."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import logging
import time
from threading import Lock
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
import uuid

import httpx
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.db.postgres import SessionLocal, engine
from app.models.product_visual_fingerprint import ProductVisualFingerprint
from app.services.catalog_fingerprint import (
    catalog_fingerprint_service,
    encode_hashes,
    fingerprint_version,
)
from app.services.rentzy_catalog import rentzy_catalog_service
from app.services.visual_fingerprint import FINGERPRINT_VERSION, build_perceptual_hashes


logger = logging.getLogger(__name__)


class CatalogSyncService:
    def __init__(self) -> None:
        self._lock = Lock()
        self._status_lock = Lock()
        self._status: Dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "products_total": 0,
            "products_processed": 0,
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
        }

    def status(self) -> Dict[str, Any]:
        with self._status_lock:
            snapshot = dict(self._status)
        return {**snapshot, "cache": catalog_fingerprint_service.status()}

    def _update_status(self, **values: Any) -> None:
        with self._status_lock:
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
        Dict[Tuple[str, str], Optional[str]],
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
            ).all()
            existing_ids: Dict[Tuple[str, str], str] = {}
            current_keys: Set[Tuple[str, str]] = set()
            source_versions: Dict[Tuple[str, str], Optional[str]] = {}
            for row_id, product_id, image_url, hashes, source_updated_at in rows:
                key = (str(product_id), image_url)
                existing_ids[key] = str(row_id)
                source_versions[key] = source_updated_at
                if fingerprint_version(hashes) >= FINGERPRINT_VERSION:
                    current_keys.add(key)
            return existing_ids, current_keys, source_versions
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
            response = client.get(image_url)
            if response.status_code != 200 or len(response.content) < 500:
                return key, None, f"HTTP {response.status_code}"
            hashes = build_perceptual_hashes(response.content)
            return key, {
                "sha256": hashlib.sha256(response.content).hexdigest(),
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

        started_at = datetime.now(timezone.utc)
        self._update_status(
            running=True,
            phase="catalog_listing",
            products_total=0,
            products_processed=0,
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
        )
        try:
            products = rentzy_catalog_service.list_all_products()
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
            existing_ids, current_keys, source_versions = self._load_existing_state()
            existing_product_ids = {key[0] for key in existing_ids}

            products_to_enrich = [
                product for product in products
                if not product.get("image_urls")
                and (force_refresh or str(product.get("product_id")) not in existing_product_ids)
            ]
            if products_to_enrich:
                worker_count = max(1, settings.CATALOG_SYNC_MAX_WORKERS)
                limits = httpx.Limits(
                    max_connections=worker_count,
                    max_keepalive_connections=worker_count,
                )
                with httpx.Client(timeout=rentzy_catalog_service.timeout, limits=limits) as client:
                    with ThreadPoolExecutor(max_workers=worker_count) as executor:
                        details = executor.map(
                            lambda product: rentzy_catalog_service.get_product_by_id(
                                product.get("product_id"),
                                client=client,
                            ),
                            products_to_enrich,
                        )
                        for index, (product, detail) in enumerate(
                            zip(products_to_enrich, details),
                            start=1,
                        ):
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

            downloaded: Dict[Tuple[str, str], Dict[str, Any]] = {}
            errors: List[Dict[str, str]] = []
            if jobs_to_fetch:
                worker_count = max(1, settings.CATALOG_SYNC_MAX_WORKERS)
                limits = httpx.Limits(
                    max_connections=max(2, worker_count),
                    max_keepalive_connections=max(2, worker_count),
                )
                with httpx.Client(timeout=15.0, follow_redirects=True, limits=limits) as client:
                    with ThreadPoolExecutor(max_workers=worker_count) as executor:
                        results = executor.map(
                            lambda job: self._download_fingerprint(client, job),
                            jobs_to_fetch,
                        )
                        for image_index, (key, result, error) in enumerate(results, start=1):
                            if result:
                                downloaded[key] = result
                            else:
                                errors.append({"product_id": key[0], "image_url": key[1], "error": error or "unknown"})
                                if len(errors) <= settings.CATALOG_SYNC_ERROR_LOG_LIMIT:
                                    logger.warning(
                                        "[CatalogSync:ImageFailed] Product=%s Index=%d/%d URL=%s Error=%s",
                                        key[0],
                                        skipped_images + image_index,
                                        len(jobs),
                                        key[1],
                                        error or "unknown",
                                    )
                            self._update_status(
                                images_processed=skipped_images + image_index,
                                images_succeeded=len(downloaded),
                                images_failed=len(errors),
                                failure_samples=errors[:settings.CATALOG_SYNC_ERROR_LOG_LIMIT],
                            )
                            if (
                                image_index % max(1, settings.CATALOG_SYNC_LOG_INTERVAL) == 0
                                or image_index == len(jobs_to_fetch)
                            ):
                                logger.info(
                                    "[CatalogSync:ImageProgress] Processed=%d/%d Downloaded=%d Failed=%d Skipped=%d",
                                    skipped_images + image_index,
                                    len(jobs),
                                    len(downloaded),
                                    len(errors),
                                    skipped_images,
                                )

            self._update_status(
                phase="database_update",
                images_processed=len(jobs),
                images_succeeded=len(downloaded),
                images_failed=len(errors),
            )
            seen_keys: Set[Tuple[str, str]] = {
                (str(product.get("product_id")), image_url)
                for product, image_url, _role in jobs
            }
            metadata_changed_keys = {
                key
                for product, image_url, _role in jobs
                for key in [(str(product.get("product_id")), image_url)]
                if key in existing_ids
                and bool(product.get("source_updated_at"))
                and str(product.get("source_updated_at")) != str(source_versions.get(key) or "")
            }
            jobs_to_persist = [
                job
                for job in jobs
                if (str(job[0].get("product_id")), job[1]) in downloaded
                or (str(job[0].get("product_id")), job[1]) in metadata_changed_keys
            ]
            inserted = 0
            updated = 0
            job_batches = list(self._chunks(jobs_to_persist, settings.CATALOG_DB_BATCH_SIZE))
            self._update_status(database_batches_total=len(job_batches))
            logger.info(
                "[CatalogSync:DatabaseStart] Rows=%d Batches=%d BatchSize=%d Existing=%d",
                len(jobs_to_persist),
                len(job_batches),
                settings.CATALOG_DB_BATCH_SIZE,
                len(existing_ids),
            )
            for batch_index, batch in enumerate(job_batches, start=1):
                batch_started = time.perf_counter()
                batch_inserted, batch_updated = self._persist_batch(batch, downloaded, existing_ids)
                inserted += batch_inserted
                updated += batch_updated
                self._update_status(
                    database_batches_processed=batch_index,
                )
                if (
                    batch_index % max(1, settings.CATALOG_SYNC_DB_LOG_INTERVAL) == 0
                    or batch_index == len(job_batches)
                ):
                    logger.info(
                        "[CatalogSync:DatabaseProgress] Batch=%d/%d Rows=%d/%d Inserted=%d Updated=%d LastBatch=%.2fs",
                        batch_index,
                        len(job_batches),
                        min(batch_index * settings.CATALOG_DB_BATCH_SIZE, len(jobs_to_persist)),
                        len(jobs_to_persist),
                        inserted,
                        updated,
                        time.perf_counter() - batch_started,
                    )

            deactivated = self._deactivate_missing(seen_keys) if max_products is None else 0

            self._update_status(phase="cache_reload")
            cache_count = catalog_fingerprint_service.warm_cache()
            result = {
                "success": True,
                "products_seen": len(products),
                "images_seen": len(jobs),
                "images_downloaded": len(downloaded),
                "inserted": inserted,
                "updated": updated,
                "deactivated": deactivated,
                "failed_images": len(errors),
                "failure_samples": errors[:10],
                "failure_summary": dict(Counter(error["error"] for error in errors)),
                "cache_fingerprints": cache_count,
            }
            self._update_status(phase="complete", last_result=result)
            logger.info("[CatalogSync:Done] %s", result)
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


catalog_sync_service = CatalogSyncService()
