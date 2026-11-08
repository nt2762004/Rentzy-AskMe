"""In-memory perceptual image matching for catalog recall.

This module is intentionally product/brand agnostic. It compares several crop
variants so a portrait uploaded from a product page can match its square CDN
thumbnail after resizing or recompression.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import io
import logging
from threading import Lock
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import httpx
from PIL import Image, ImageOps


logger = logging.getLogger(__name__)

FINGERPRINT_VERSION = 2


@dataclass(frozen=True)
class FingerprintMatch:
    product_id: Any
    distance: int
    image_url: str


def _crop_variants(image: Image.Image) -> Iterable[Image.Image]:
    image = ImageOps.exif_transpose(image).convert("RGB")
    yield image
    width, height = image.size
    side = min(width, height)
    if height > width:
        max_top = height - side
        for ratio in (0.0, 0.25, 0.5, 0.75, 1.0):
            top = int(max_top * ratio)
            yield image.crop((0, top, side, top + side))
    elif width > height:
        max_left = width - side
        for ratio in (0.0, 0.25, 0.5, 0.75, 1.0):
            left = int(max_left * ratio)
            yield image.crop((left, 0, left + side, side))

    # Product pages and social posts frequently compose two lookbook photos in
    # one canvas. These multi-scale regions let a standalone upload match the
    # corresponding part of that composite without depending on a brand or SKU.
    normalized_regions = [
        (0.0, 0.0, 0.50, 1.0),
        (0.50, 0.0, 1.0, 1.0),
        (0.0, 0.0, 2 / 3, 1.0),
        (1 / 3, 0.0, 1.0, 1.0),
        (0.0, 0.0, 0.75, 1.0),
        (0.25, 0.0, 1.0, 1.0),
        (0.0, 0.0, 1.0, 0.50),
        (0.0, 0.50, 1.0, 1.0),
        (0.0, 0.0, 1.0, 2 / 3),
        (0.0, 1 / 3, 1.0, 1.0),
        (0.0, 0.0, 1.0, 0.75),
        (0.0, 0.25, 1.0, 1.0),
        (0.0, 0.0, 0.50, 0.50),
        (0.50, 0.0, 1.0, 0.50),
        (0.0, 0.50, 0.50, 1.0),
        (0.50, 0.50, 1.0, 1.0),
        (0.10, 0.10, 0.90, 0.90),
    ]
    for left, top, right, bottom in normalized_regions:
        box = (
            int(width * left),
            int(height * top),
            max(int(width * right), int(width * left) + 1),
            max(int(height * bottom), int(height * top) + 1),
        )
        region = image.crop(box)
        if min(region.size) >= 48:
            yield region


def _combined_hash(image: Image.Image) -> int:
    def pixels(img: Image.Image) -> List[int]:
        flattened = getattr(img, "get_flattened_data", None)
        return list(flattened() if flattened else img.getdata())

    gray = image.convert("L")
    dhash_img = gray.resize((9, 8), Image.Resampling.LANCZOS)
    dhash_pixels = pixels(dhash_img)
    dhash = 0
    for row in range(8):
        offset = row * 9
        for col in range(8):
            dhash = (dhash << 1) | int(dhash_pixels[offset + col] > dhash_pixels[offset + col + 1])

    ahash_img = gray.resize((8, 8), Image.Resampling.LANCZOS)
    ahash_pixels = pixels(ahash_img)
    mean = sum(ahash_pixels) / len(ahash_pixels)
    ahash = 0
    for value in ahash_pixels:
        ahash = (ahash << 1) | int(value >= mean)
    return (dhash << 64) | ahash


def build_perceptual_hashes(image_bytes: bytes) -> Tuple[int, ...]:
    with Image.open(io.BytesIO(image_bytes)) as image:
        image.load()
        return tuple(dict.fromkeys(_combined_hash(variant) for variant in _crop_variants(image)))


def hash_distance(left: Sequence[int], right: Sequence[int]) -> int:
    if not left or not right:
        return 128
    return min((a ^ b).bit_count() for a in left for b in right)


def regional_hash_match_stats(
    left: Sequence[int],
    right: Sequence[int],
    *,
    max_distance: int,
) -> Tuple[int, int]:
    """Return minimum distance and distinct agreeing region-pair count.

    A greedy one-to-one assignment prevents one generic patch from inflating
    the evidence by matching every crop on the other image.
    """
    if not left or not right:
        return 128, 0
    best_distance = 128
    pairs = []
    for left_index, a in enumerate(left):
        for right_index, b in enumerate(right):
            distance = (a ^ b).bit_count()
            best_distance = min(best_distance, distance)
            if distance <= max_distance:
                pairs.append((distance, left_index, right_index))
    pairs.sort()
    used_left = set()
    used_right = set()
    matches = 0
    for _distance, left_index, right_index in pairs:
        if left_index in used_left or right_index in used_right:
            continue
        used_left.add(left_index)
        used_right.add(right_index)
        matches += 1
    return best_distance, matches


class VisualFingerprintService:
    def __init__(self, timeout: float = 5.0, max_workers: int = 8):
        self.timeout = timeout
        self.max_workers = max_workers
        self._cache: Dict[str, Tuple[int, ...]] = {}
        self._cache_lock = Lock()

    def _get_cached(self, url: str) -> Optional[Tuple[int, ...]]:
        with self._cache_lock:
            return self._cache.get(url)

    def _set_cached(self, url: str, hashes: Tuple[int, ...]) -> None:
        with self._cache_lock:
            if len(self._cache) >= 2048:
                self._cache.pop(next(iter(self._cache)))
            self._cache[url] = hashes

    def _fetch_hashes(self, client: httpx.Client, url: str) -> Optional[Tuple[int, ...]]:
        cached = self._get_cached(url)
        if cached is not None:
            return cached
        try:
            response = client.get(url)
            if response.status_code != 200 or len(response.content) < 500:
                return None
            hashes = build_perceptual_hashes(response.content)
            self._set_cached(url, hashes)
            return hashes
        except Exception:
            return None

    def rank_products(
        self,
        image_bytes: bytes,
        products: Sequence[Dict[str, Any]],
        *,
        alternate_images: bool = False,
        max_alternates: int = 3,
    ) -> List[FingerprintMatch]:
        query_hashes = build_perceptual_hashes(image_bytes)
        jobs: List[Tuple[Any, str]] = []
        for product in products:
            urls = [product.get("primary_image_url")]
            if alternate_images:
                urls.extend((product.get("image_urls") or [])[:max_alternates])
            for url in dict.fromkeys(str(url) for url in urls if url and str(url).startswith("http")):
                jobs.append((product.get("product_id"), url))

        best_by_product: Dict[Any, FingerprintMatch] = {}
        with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
            def compare(job: Tuple[Any, str]) -> Optional[FingerprintMatch]:
                product_id, url = job
                hashes = self._fetch_hashes(client, url)
                if not hashes:
                    return None
                return FingerprintMatch(product_id, hash_distance(query_hashes, hashes), url)

            with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                for match in executor.map(compare, jobs):
                    if not match:
                        continue
                    current = best_by_product.get(match.product_id)
                    if current is None or match.distance < current.distance:
                        best_by_product[match.product_id] = match

        return sorted(best_by_product.values(), key=lambda item: item.distance)


visual_fingerprint_service = VisualFingerprintService()
