from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional

class Settings(BaseSettings):
    PROJECT_NAME: str = "Rentzy Knowledge Base API"
    DEBUG: bool = True
    API_V1_STR: str = "/api/v1"

    # PostgreSQL Config
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "rentzy_kb"
    DATABASE_URL: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/rentzy_kb"
    DB_POOL_RECYCLE_SECONDS: int = 300

    # Qdrant Config
    QDRANT_HOST: str = "localhost"
    QDRANT_PORT: int = 6333
    QDRANT_API_KEY: Optional[str] = None
    QDRANT_COLLECTION_NAME: str = "rentzy_knowledge"
    QDRANT_URL: str = "http://localhost:6333"

    # Redis Config
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_PASSWORD: Optional[str] = None
    REDIS_DB: int = 0
    REDIS_TTL: int = 86400
    REDIS_URL: Optional[str] = None

    # Gemini & Embedding Config
    GEMINI_API_KEY: Optional[str] = None
    LLM_MODEL_NAME: str = "gemini-3.5-flash-lite"
    LLM_FALLBACK_MODELS: list[str] = [
        "gemini-3.5-flash",
        "gemini-3.6-flash",
        "gemini-3.1-flash-lite",
    ]
    EMBEDDING_MODEL_NAME: str = "gemini-embedding-2"
    EMBEDDING_DIMENSION: int = 3072
    GEMINI_EMBEDDING_RPM_LIMIT: int = 100
    GEMINI_EMBEDDING_EFFECTIVE_RPM: int = 90
    GEMINI_EMBEDDING_BACKGROUND_RPM: int = 60
    GEMINI_EMBEDDING_RATE_MAX_WAIT_SECONDS: float = 90.0

    # Catalog-first visual retrieval (production NumPy matrix)
    CATALOG_RETRIEVAL_ENABLED: bool = True
    CATALOG_RETRIEVAL_DIMENSION: int = 768
    CATALOG_RETRIEVAL_PREPROCESSING_VERSION: str = "full-v1"
    CATALOG_RETRIEVAL_IMAGES_PER_PRODUCT: int = 1
    CATALOG_RETRIEVAL_TOP_K: int = 20
    CATALOG_RETRIEVAL_MIN_COVERAGE: float = 0.95
    CATALOG_RETRIEVAL_MIN_SCORE: float = 0.60
    CATALOG_RETRIEVAL_EXACT_SCORE: float = 0.92
    CATALOG_RETRIEVAL_EXACT_MARGIN: float = 0.06
    CATALOG_RETRIEVAL_AMBIGUOUS_MARGIN: float = 0.03
    CATALOG_RETRIEVAL_VLM_EXACT_MIN_SCORE: float = 0.90
    CATALOG_RETRIEVAL_MAX_IMAGE_DIMENSION: int = 1600
    CATALOG_RETRIEVAL_DOWNLOAD_TIMEOUT: float = 12.0
    CATALOG_RETRIEVAL_DB_BATCH_SIZE: int = 25
    CATALOG_RETRIEVAL_CACHE_LOAD_LOG_INTERVAL: int = 1000
    CATALOG_RETRIEVAL_SYNC_ON_STARTUP: bool = False
    CATALOG_RETRIEVAL_VLM_AMBIGUOUS_ONLY: bool = True
    GOOGLE_LENS_FALLBACK_ONLY: bool = True

    # Feature Flags
    ENABLE_PRODUCT_RECOMMENDATIONS: bool = False
    ENABLE_BRAND_REGISTRY: bool = True
    BRAND_SYNC_ON_STARTUP: bool = True
    BRAND_CACHE_VERSION_CHECK_SECONDS: int = 60
    BRAND_SYNC_STALE_SECONDS: int = 300
    ENABLE_CATALOG_FINGERPRINT: bool = True
    CATALOG_SYNC_ON_STARTUP: bool = False
    CATALOG_SYNC_MAX_WORKERS: int = 6
    CATALOG_DB_BATCH_SIZE: int = 500
    CATALOG_DB_RETRY_ATTEMPTS: int = 4
    CATALOG_SYNC_LOG_INTERVAL: int = 250
    CATALOG_SYNC_DB_LOG_INTERVAL: int = 5
    CATALOG_SYNC_ERROR_LOG_LIMIT: int = 20
    CATALOG_FINGERPRINT_MAX_DISTANCE: int = 12
    CATALOG_FINGERPRINT_STRONG_DISTANCE: int = 4
    CATALOG_FINGERPRINT_EXACT_DISTANCE: int = 4
    CATALOG_FINGERPRINT_EXACT_MIN_REGIONS: int = 2
    CATALOG_FINGERPRINT_MIN_MARGIN: int = 6
    CATALOG_FINGERPRINT_RECALL_DISTANCE: int = 24
    CATALOG_FINGERPRINT_RECALL_TOP_K: int = 12
    CATALOG_FINGERPRINT_LOAD_BATCH_SIZE: int = 1000
    CATALOG_FINGERPRINT_LOAD_LOG_INTERVAL: int = 5000
    CATALOG_FINGERPRINT_RANK_CACHE_SIZE: int = 2
    CATALOG_MODEL_MATCH_MIN_SCORE: float = 0.72
    CATALOG_MODEL_MATCH_MIN_TOKENS: int = 2
    CATALOG_UNVERIFIED_RERANK_MAX_SCORE: float = 0.84
    CATALOG_VISUAL_IDENTITY_MIN_SCORE: float = 0.88

    # SerpApi (Google Lens Reverse Search) Config
    SERPAPI_KEY: Optional[str] = None
    LENS_COUNTRY: str = "vn"
    LENS_LANGUAGE: str = "vi"
    LENS_RENTZY_QUERY: str = "site:rentzy.vn"
    LENS_MIN_BRAND_CONFIDENCE: float = 0.72
    LENS_MIN_BRAND_MARGIN: float = 0.12
    LENS_MIN_INDEPENDENT_SOURCES: int = 2
    LENS_CACHE_VERSION: str = "rentzy-first-v1"

    # Meta (Facebook Messenger & Instagram) Config
    META_VERIFY_TOKEN: str = "rentzy_meta_2026"
    META_PAGE_ACCESS_TOKEN: Optional[str] = None
    META_API_VERSION: str = "v19.0"

    # Admin Dashboard Security
    ADMIN_PASSWORD: str = "rentzy@admin2026"
    ADMIN_SESSION_SECRET: str = "rentzy_super_secret_admin_key_2026_xyz"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()
