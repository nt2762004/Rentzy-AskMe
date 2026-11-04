"""Canonical helpers for Rentzy storefront product URLs."""

from __future__ import annotations

import re
import unicodedata
from typing import Optional, Union
from urllib.parse import urlparse


def slugify_rentzy_product_name(name: Optional[str]) -> str:
    value = str(name or "").strip().lower().replace("đ", "d")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    # Preserve the hyphen in "CODE - Name" while replacing surrounding spaces,
    # matching the storefront's triple-hyphen convention.
    value = re.sub(r"\s+", "-", value)
    value = re.sub(r"[^a-z0-9-]", "", value)
    return value.strip("-")


def build_rentzy_product_url(
    product_id: Union[int, str, None],
    product_name: Optional[str],
) -> Optional[str]:
    if product_id is None or not str(product_id).strip().isdigit():
        return None
    pid = str(product_id).strip()
    slug = slugify_rentzy_product_name(product_name)
    if not slug:
        return f"https://rentzy.vn/product/{pid}"
    return f"https://rentzy.vn/product/{slug}.prod.{pid}"


def extract_rentzy_product_id(url: Optional[str]) -> Optional[int]:
    if not url:
        return None
    try:
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        if hostname != "rentzy.vn" and not hostname.endswith(".rentzy.vn"):
            return None
        path = parsed.path or ""
    except Exception:
        return None

    match = re.search(r"\.prod\.(\d+)(?:$|/)", path, flags=re.IGNORECASE)
    if not match:
        match = re.fullmatch(r"/product/(\d+)/?", path, flags=re.IGNORECASE)
    return int(match.group(1)) if match else None
