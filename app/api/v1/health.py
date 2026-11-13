from fastapi import APIRouter, Response, status

from app.core.config import settings
from app.core.readiness import readiness_state

router = APIRouter()


@router.get("/health", tags=["Health"], operation_id="health_check")
@router.head("/health", tags=["Health"], include_in_schema=False)
def health_check():
    return {
        "status": "online",
        "project": settings.PROJECT_NAME,
        "api_version": settings.API_V1_STR,
    }


@router.get("/ready", tags=["Health"], operation_id="readiness_check")
def readiness_check(response: Response):
    components = readiness_state.snapshot()
    ready = all(components.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if ready else "not_ready", "components": components}
