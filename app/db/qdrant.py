"""Qdrant connection and knowledge-collection initialization."""

import logging

from qdrant_client import QdrantClient
from qdrant_client.http import models

from app.core.config import settings


logger = logging.getLogger(__name__)


def get_qdrant_client(timeout: float = 5.0) -> QdrantClient:
    """Create the Qdrant client used by the knowledge base."""
    if settings.QDRANT_API_KEY:
        return QdrantClient(
            url=settings.QDRANT_URL,
            api_key=settings.QDRANT_API_KEY,
            timeout=timeout,
        )
    return QdrantClient(url=settings.QDRANT_URL, timeout=timeout)


def init_qdrant_collection(
    client: QdrantClient = None,
    force_recreate: bool = False,
) -> None:
    """Ensure the document-knowledge collection and payload indexes exist."""
    try:
        active_client = client or get_qdrant_client()
        collection_name = settings.QDRANT_COLLECTION_NAME
        collection_names = [item.name for item in active_client.get_collections().collections]
    except Exception as exc:
        logger.warning(
            "Không thể kết nối Qdrant khi khởi động (%s). Bỏ qua bước kiểm tra collection.",
            exc,
        )
        raise

    need_recreate = force_recreate
    if collection_name in collection_names and not force_recreate:
        info = active_client.get_collection(collection_name)
        vectors = info.config.params.vectors
        if isinstance(vectors, dict):
            need_recreate = True
        elif getattr(vectors, "size", None) != settings.EMBEDDING_DIMENSION:
            need_recreate = True

    if need_recreate and collection_name in collection_names:
        active_client.delete_collection(collection_name)
        collection_names.remove(collection_name)

    if collection_name not in collection_names:
        active_client.create_collection(
            collection_name=collection_name,
            vectors_config=models.VectorParams(
                size=settings.EMBEDDING_DIMENSION,
                distance=models.Distance.COSINE,
            ),
        )

    payload_fields = [
        ("status", models.PayloadSchemaType.KEYWORD),
        ("topic", models.PayloadSchemaType.KEYWORD),
        ("sub_topic", models.PayloadSchemaType.KEYWORD),
        ("content_type", models.PayloadSchemaType.KEYWORD),
        ("target_audience", models.PayloadSchemaType.KEYWORD),
        ("heading_level", models.PayloadSchemaType.INTEGER),
        ("record_id", models.PayloadSchemaType.KEYWORD),
        ("approver", models.PayloadSchemaType.KEYWORD),
        ("version", models.PayloadSchemaType.KEYWORD),
        ("source_url", models.PayloadSchemaType.KEYWORD),
        ("document_id", models.PayloadSchemaType.KEYWORD),
    ]
    for field_name, field_type in payload_fields:
        try:
            active_client.create_payload_index(
                collection_name=collection_name,
                field_name=field_name,
                field_schema=field_type,
            )
        except Exception:
            pass
