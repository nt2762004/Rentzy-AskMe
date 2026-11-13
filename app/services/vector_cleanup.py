"""Durable Qdrant cleanup jobs stored in PostgreSQL."""

import logging
from typing import Optional

from qdrant_client import QdrantClient
from qdrant_client.http import models
from sqlalchemy.orm import Session

from app.db.qdrant import get_qdrant_client
from app.models.qdrant_cleanup_job import QdrantCleanupJob

logger = logging.getLogger(__name__)


class VectorCleanupService:
    def process_job(
        self,
        db: Session,
        job: QdrantCleanupJob,
        qdrant_client: Optional[QdrantClient] = None,
    ) -> bool:
        if job.status == "completed":
            return True
        try:
            (qdrant_client or get_qdrant_client()).delete(
                collection_name=job.collection_name,
                points_selector=models.PointIdsList(points=list(job.point_ids or [])),
            )
            job.status = "completed"
            job.last_error = None
            job.attempts = int(job.attempts or 0) + 1
            db.commit()
            return True
        except Exception as exc:
            job.status = "pending"
            job.attempts = int(job.attempts or 0) + 1
            job.last_error = str(exc)[:1000]
            db.commit()
            logger.warning("[VectorCleanup:Pending] Job=%s Attempts=%s", job.id, job.attempts)
            return False

    def drain(self, db: Session, limit: int = 25) -> int:
        jobs = (
            db.query(QdrantCleanupJob)
            .filter(QdrantCleanupJob.status == "pending")
            .order_by(QdrantCleanupJob.created_at.asc())
            .limit(max(1, limit))
            .all()
        )
        return sum(1 for job in jobs if self.process_job(db, job))


vector_cleanup_service = VectorCleanupService()
