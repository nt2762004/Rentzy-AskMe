"""Evidence-based brand resolution for visual search.

The resolver is intentionally brand-agnostic.  It ranks independent evidence
and refuses to guess when the leading candidate is weak or ambiguous.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Dict, Iterable, List, Optional, Sequence


EVIDENCE_WEIGHTS: Dict[str, float] = {
    "rentzy_product": 1.60,
    "rentzy_page": 1.20,
    "partner_mention": 0.55,
    "title": 0.28,
    "domain": 0.16,
    "source": 0.10,
    "knowledge_graph": 0.18,
}

VERIFIED_BRAND_SOURCES = {
    "rentzy_direct_product",
    "rentzy_catalog_exact",
    "exact_image_bytes",
    "perceptual_image_match",
    "regional_perceptual_match",
    "garment_ocr_verified",
}


def is_brand_identity_verified(
    *,
    source: Optional[str],
    confidence: float = 0.0,
    has_direct_rentzy_product: bool = False,
    explicitly_verified: bool = False,
    min_lens_confidence: float = 0.72,
) -> bool:
    """Return whether a brand is strong enough to constrain catalog recall.

    Registry membership only establishes that a brand exists on Rentzy.  It is
    deliberately excluded here: a weak Lens/Gemini hint must remain a hypothesis
    until first-party, OCR, exact-image or promoted Lens evidence verifies it.
    """
    if explicitly_verified or has_direct_rentzy_product:
        return True
    normalized_source = (source or "unverified").strip().lower()
    if normalized_source in VERIFIED_BRAND_SOURCES:
        return True
    return normalized_source == "google_lens" and float(confidence or 0.0) >= min_lens_confidence


@dataclass(frozen=True)
class BrandEvidence:
    brand: str
    source_id: str
    kind: str
    visual_rank: int = 1
    is_partner: bool = False


@dataclass(frozen=True)
class BrandDecision:
    brand: Optional[str]
    confidence: float
    accepted: bool
    reason: str
    independent_sources: int = 0
    runner_up_confidence: float = 0.0
    has_rentzy_evidence: bool = False
    # Highest-scoring candidate even when it is not safe to present to users.
    # Downstream code may use this only as a catalog lookup hint; a successful
    # Rentzy product match is still required before it becomes authoritative.
    candidate_brand: Optional[str] = None


@dataclass(frozen=True)
class BrandOverrideDecision:
    """Decision for a cross-brand catalog candidate.

    Visual similarity is deliberately not treated as independent identity
    evidence.  An override needs an exact structural match plus corroboration
    from first-party/product, image, lookbook, OCR or model-name evidence.
    """

    allowed: bool
    action: str
    reason: str
    evidence: tuple[str, ...] = ()
    required_evidence: int = 0


def resolve_brand_override(
    *,
    brands_compatible: bool,
    initial_source: Optional[str],
    initial_confidence: float,
    visual_score: float,
    previous_brand_score: float,
    is_exact_design_match: bool,
    match_level: Optional[str] = None,
    same_garment_structure: Optional[bool] = None,
    major_mismatch: bool = False,
    independent_evidence: Sequence[str] = (),
) -> BrandOverrideDecision:
    """Apply an asymmetric, evidence-based cross-brand override policy."""
    if brands_compatible:
        return BrandOverrideDecision(True, "KEEP_BRAND", "brands_compatible")

    evidence = tuple(dict.fromkeys(str(item).strip() for item in independent_evidence if str(item).strip()))
    level = (match_level or ("exact" if is_exact_design_match else "similar")).strip().lower()
    structure_matches = is_exact_design_match if same_garment_structure is None else bool(same_garment_structure)

    if major_mismatch:
        return BrandOverrideDecision(False, "KEEP_BRAND", "major_design_mismatch", evidence)
    if not is_exact_design_match or level != "exact" or not structure_matches:
        return BrandOverrideDecision(False, "KEEP_BRAND", "not_exact_structural_match", evidence)

    source = (initial_source or "unverified").strip().lower()
    # A promoted Lens brand has already passed the upstream evidence resolver;
    # confidence can be absent in older callers, so provenance is authoritative.
    verified_lens = source == "google_lens"
    first_party = any(
        item in {
            "direct_rentzy_product",
            "exact_image_bytes",
            "perceptual_image_match",
            "regional_perceptual_match",
        }
        for item in evidence
    )

    min_score = 0.95 if verified_lens else 0.92
    required_evidence = 2 if verified_lens else 1
    if first_party:
        required_evidence = 1

    if visual_score < min_score:
        return BrandOverrideDecision(
            False, "KEEP_BRAND", "visual_score_below_override_threshold", evidence, required_evidence
        )

    margin = visual_score - max(0.0, previous_brand_score)
    if not first_party and margin < 0.15:
        return BrandOverrideDecision(
            False, "KEEP_BRAND", "insufficient_score_margin", evidence, required_evidence
        )
    if len(evidence) < required_evidence:
        return BrandOverrideDecision(
            False, "KEEP_BRAND", "insufficient_independent_override_evidence", evidence, required_evidence
        )

    return BrandOverrideDecision(
        True,
        "OVERRIDE_BRAND",
        "cross_brand_exact_match_corroborated",
        evidence,
        required_evidence,
    )


def _normalise_key(value: str) -> str:
    return " ".join((value or "").casefold().split())


def resolve_brand_evidence(
    evidence: Iterable[BrandEvidence],
    *,
    min_confidence: float = 0.72,
    min_margin: float = 0.12,
    min_independent_sources: int = 2,
) -> BrandDecision:
    """Resolve a brand from independent evidence, or explicitly stay unsure.

    Repeated results from the same domain count once per candidate.  A verified
    Rentzy page/product is first-party evidence and may stand on its own.  All
    other candidates must clear confidence, margin and source-count gates.
    """
    grouped: Dict[str, Dict[str, object]] = {}

    for item in evidence:
        key = _normalise_key(item.brand)
        if not key or item.kind not in EVIDENCE_WEIGHTS:
            continue

        candidate = grouped.setdefault(
            key,
            {
                "display_name": item.brand.strip(),
                "sources": {},
                "is_partner": False,
                "has_rentzy": False,
            },
        )
        candidate["is_partner"] = bool(candidate["is_partner"] or item.is_partner)
        if item.kind in {"rentzy_product", "rentzy_page"}:
            candidate["has_rentzy"] = True

        rank = max(1, int(item.visual_rank or 1))
        rank_factor = 1.0 / (1.0 + 0.08 * (rank - 1))
        contribution = EVIDENCE_WEIGHTS[item.kind] * rank_factor

        # One reposting domain must not manufacture consensus by producing many
        # Lens results. Keep only its strongest contribution for this brand.
        source_key = _normalise_key(item.source_id) or f"unknown:{rank}"
        sources: Dict[str, float] = candidate["sources"]  # type: ignore[assignment]
        sources[source_key] = max(sources.get(source_key, 0.0), contribution)

    if not grouped:
        return BrandDecision(None, 0.0, False, "no_valid_evidence")

    ranked: List[Dict[str, object]] = []
    for candidate in grouped.values():
        sources: Dict[str, float] = candidate["sources"]  # type: ignore[assignment]
        raw_score = sum(sources.values())
        if candidate["is_partner"]:
            raw_score += 0.18
        confidence = 1.0 - math.exp(-raw_score)
        ranked.append(
            {
                **candidate,
                "confidence": confidence,
                "source_count": len(sources),
            }
        )

    ranked.sort(key=lambda item: float(item["confidence"]), reverse=True)
    top = ranked[0]
    runner_up = float(ranked[1]["confidence"]) if len(ranked) > 1 else 0.0
    confidence = float(top["confidence"])
    margin = confidence - runner_up
    source_count = int(top["source_count"])
    has_rentzy = bool(top["has_rentzy"])

    if has_rentzy:
        accepted = confidence >= min(0.65, min_confidence)
        reason = "verified_by_rentzy" if accepted else "weak_rentzy_evidence"
    else:
        required_sources = min_independent_sources if top["is_partner"] else max(3, min_independent_sources)
        accepted = (
            confidence >= min_confidence
            and margin >= min_margin
            and source_count >= required_sources
        )
        if confidence < min_confidence:
            reason = "confidence_below_threshold"
        elif margin < min_margin:
            reason = "ambiguous_candidates"
        elif source_count < required_sources:
            reason = "insufficient_independent_sources"
        else:
            reason = "independent_source_consensus"

    return BrandDecision(
        brand=str(top["display_name"]) if accepted else None,
        confidence=round(confidence, 4),
        accepted=accepted,
        reason=reason,
        independent_sources=source_count,
        runner_up_confidence=round(runner_up, 4),
        has_rentzy_evidence=has_rentzy,
        candidate_brand=str(top["display_name"]),
    )
