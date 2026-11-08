"""Shared error classification for Gemini embedding operations."""

from __future__ import annotations

import re
from typing import Optional, Tuple


class EmbeddingQuotaExhausted(RuntimeError):
    """Gemini embedding quota is unavailable until a later time."""

    def __init__(
        self,
        *,
        retry_after_seconds: Optional[float] = None,
        quota_scope: str = "unknown",
    ) -> None:
        self.retry_after_seconds = retry_after_seconds
        self.quota_scope = quota_scope
        retry_text = (
            f"; retry after {max(0, int(retry_after_seconds))}s"
            if retry_after_seconds is not None
            else ""
        )
        super().__init__(f"Gemini embedding quota exhausted ({quota_scope}){retry_text}")


def embedding_quota_details(exc: Exception) -> Optional[Tuple[Optional[float], str]]:
    """Return retry delay and quota scope when *exc* is a Gemini 429 response."""
    if isinstance(exc, EmbeddingQuotaExhausted):
        return exc.retry_after_seconds, exc.quota_scope

    message = str(exc)
    normalized = message.lower()
    is_quota_error = (
        ("429" in normalized or "resource_exhausted" in normalized)
        and ("quota" in normalized or "limit exceeded" in normalized)
    )
    if not is_quota_error:
        return None

    retry_after: Optional[float] = None
    retry_delay = re.search(
        r"retrydelay['\"\s:]+(?P<seconds>\d+(?:\.\d+)?)s",
        normalized,
    )
    if retry_delay:
        retry_after = float(retry_delay.group("seconds"))
    else:
        retry_in = re.search(
            r"retry in\s+(?:(?P<hours>\d+(?:\.\d+)?)h)?"
            r"(?:(?P<minutes>\d+(?:\.\d+)?)m)?"
            r"(?:(?P<seconds>\d+(?:\.\d+)?)s)?",
            normalized,
        )
        if retry_in:
            retry_after = (
                float(retry_in.group("hours") or 0) * 3600
                + float(retry_in.group("minutes") or 0) * 60
                + float(retry_in.group("seconds") or 0)
            )

    daily_markers = ("per day", "requestsperday", "requests_per_day", "daily")
    scope = "daily" if any(marker in normalized for marker in daily_markers) else "temporary"
    return retry_after, scope


def raise_for_embedding_quota(exc: Exception) -> None:
    """Raise a structured quota exception while preserving the original cause."""
    details = embedding_quota_details(exc)
    if details is None:
        return
    if isinstance(exc, EmbeddingQuotaExhausted):
        raise exc
    retry_after, quota_scope = details
    raise EmbeddingQuotaExhausted(
        retry_after_seconds=retry_after,
        quota_scope=quota_scope,
    ) from exc
