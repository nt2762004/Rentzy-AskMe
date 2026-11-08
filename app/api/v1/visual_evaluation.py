"""Admin endpoints for labelled visual-search cases and benchmark runs."""

import json
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.auth import verify_admin_access
from app.db.postgres import get_db
from app.models.visual_search_evaluation import VisualBenchmarkRun, VisualEvaluationCase
from app.models.product_visual_fingerprint import ProductVisualFingerprint
from app.schemas.visual_evaluation import (
    VisualEvaluationCaseCreate,
    VisualEvaluationCaseOut,
    VisualEvaluationCaseUpdate,
)
from app.services.visual_benchmark import visual_benchmark_service


router = APIRouter(prefix="/visual-evaluation", tags=["Visual Evaluation"])


@router.get("/summary")
def evaluation_summary(
    db: Session = Depends(get_db),
    _admin: bool = Depends(verify_admin_access),
):
    active_cases = (
        db.query(func.count(VisualEvaluationCase.id))
        .filter(VisualEvaluationCase.is_active.is_(True))
        .scalar()
        or 0
    )
    type_rows = (
        db.query(VisualEvaluationCase.case_type, func.count(VisualEvaluationCase.id))
        .filter(VisualEvaluationCase.is_active.is_(True))
        .group_by(VisualEvaluationCase.case_type)
        .all()
    )
    latest = (
        db.query(VisualBenchmarkRun)
        .order_by(VisualBenchmarkRun.created_at.desc())
        .first()
    )
    return {
        "active_cases": int(active_cases),
        "cases_by_type": {case_type: int(count) for case_type, count in type_rows},
        "latest_run": (
            {
                "id": latest.id,
                "retriever_name": latest.retriever_name,
                "retriever_version": latest.retriever_version,
                "status": latest.status,
                "total_cases": latest.total_cases,
                "processed_cases": latest.processed_cases,
                "metrics": json.loads(latest.metrics_json) if latest.metrics_json else None,
                "error": latest.error,
                "started_at": latest.started_at,
                "finished_at": latest.finished_at,
            }
            if latest
            else None
        ),
    }


@router.get("/cases", response_model=list[VisualEvaluationCaseOut])
def list_cases(
    active_only: bool = True,
    case_type: Optional[str] = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    _admin: bool = Depends(verify_admin_access),
):
    query = db.query(VisualEvaluationCase)
    if active_only:
        query = query.filter(VisualEvaluationCase.is_active.is_(True))
    if case_type:
        query = query.filter(VisualEvaluationCase.case_type == case_type)
    return (
        query.order_by(VisualEvaluationCase.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )


@router.post("/cases", response_model=VisualEvaluationCaseOut, status_code=201)
def create_case(
    payload: VisualEvaluationCaseCreate,
    db: Session = Depends(get_db),
    _admin: bool = Depends(verify_admin_access),
):
    item = VisualEvaluationCase(
        query_image_url=str(payload.query_image_url),
        expected_product_id=payload.expected_product_id,
        expected_brand_id=payload.expected_brand_id,
        expected_brand_name=payload.expected_brand_name,
        case_type=payload.case_type,
        source=payload.source,
        notes=payload.notes,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.post("/cases/seed-catalog")
def seed_catalog_cases(
    product_limit: int = Query(default=100, ge=1, le=2000),
    images_per_product: int = Query(default=1, ge=1, le=6),
    db: Session = Depends(get_db),
    _admin: bool = Depends(verify_admin_access),
):
    """Seed deterministic catalog-original cases without downloading images."""
    rows = (
        db.query(ProductVisualFingerprint)
        .filter(ProductVisualFingerprint.is_active.is_(True))
        .order_by(
            ProductVisualFingerprint.product_id.asc(),
            ProductVisualFingerprint.image_role.desc(),
            ProductVisualFingerprint.image_url.asc(),
        )
        .all()
    )
    existing_urls = {
        url
        for (url,) in db.query(VisualEvaluationCase.query_image_url).all()
    }
    product_counts: dict[str, int] = {}
    selected_products: set[str] = set()
    created = 0
    skipped = 0
    for row in rows:
        product_id = str(row.product_id)
        if product_id not in selected_products:
            if len(selected_products) >= product_limit:
                break
            selected_products.add(product_id)
        if product_counts.get(product_id, 0) >= images_per_product:
            continue
        product_counts[product_id] = product_counts.get(product_id, 0) + 1
        if row.image_url in existing_urls:
            skipped += 1
            continue
        db.add(
            VisualEvaluationCase(
                query_image_url=row.image_url,
                expected_product_id=product_id,
                expected_brand_id=str(row.brand_id) if row.brand_id is not None else None,
                expected_brand_name=row.brand_name,
                case_type="catalog_original",
                source="catalog_seed",
                notes=f"Seeded from catalog image role={row.image_role}",
            )
        )
        existing_urls.add(row.image_url)
        created += 1
    db.commit()
    return {
        "success": True,
        "products_selected": len(selected_products),
        "cases_created": created,
        "duplicates_skipped": skipped,
    }


@router.patch("/cases/{case_id}", response_model=VisualEvaluationCaseOut)
def update_case(
    case_id: str,
    payload: VisualEvaluationCaseUpdate,
    db: Session = Depends(get_db),
    _admin: bool = Depends(verify_admin_access),
):
    item = db.get(VisualEvaluationCase, case_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Visual evaluation case not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(item, field, value)
    if item.case_type != "not_in_catalog" and not item.expected_product_id:
        raise HTTPException(
            status_code=422,
            detail="expected_product_id is required unless case_type=not_in_catalog",
        )
    db.commit()
    db.refresh(item)
    return item


@router.post("/runs")
def start_benchmark(
    background_tasks: BackgroundTasks,
    retriever_name: str = Query(default="fingerprint", pattern="^[a-z0-9_-]+$"),
    limit: Optional[int] = Query(default=None, ge=1, le=5000),
    output_dimensionality: int = Query(default=768),
    candidate_product_limit: int = Query(default=100, ge=10, le=2000),
    images_per_product: int = Query(default=1, ge=1, le=6),
    _admin: bool = Depends(verify_admin_access),
):
    status = visual_benchmark_service.status()
    if status.get("running"):
        return {"accepted": False, "reason": "benchmark_already_running", **status}
    if retriever_name not in {"fingerprint", "gemini"}:
        raise HTTPException(status_code=422, detail="Unsupported retriever_name")
    if retriever_name == "gemini" and output_dimensionality not in {768, 1536, 3072}:
        raise HTTPException(
            status_code=422,
            detail="output_dimensionality must be 768, 1536, or 3072",
        )
    background_tasks.add_task(
        visual_benchmark_service.run,
        retriever_name=retriever_name,
        limit=limit,
        output_dimensionality=output_dimensionality,
        candidate_product_limit=candidate_product_limit,
        images_per_product=images_per_product,
    )
    return {
        "accepted": True,
        "retriever_name": retriever_name,
        "output_dimensionality": output_dimensionality if retriever_name == "gemini" else None,
        "candidate_product_limit": candidate_product_limit,
        "images_per_product": images_per_product,
    }


@router.get("/status")
def benchmark_status(_admin: bool = Depends(verify_admin_access)):
    return visual_benchmark_service.status()


@router.get("/runs/{run_id}")
def get_benchmark_run(
    run_id: str,
    db: Session = Depends(get_db),
    _admin: bool = Depends(verify_admin_access),
):
    run = db.get(VisualBenchmarkRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Benchmark run not found")
    return {
        "id": run.id,
        "retriever_name": run.retriever_name,
        "retriever_version": run.retriever_version,
        "status": run.status,
        "total_cases": run.total_cases,
        "processed_cases": run.processed_cases,
        "metrics": json.loads(run.metrics_json) if run.metrics_json else None,
        "error": run.error,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }
