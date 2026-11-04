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

    # Qdrant Config
    QDRANT_HOST: str = "localhost"
    QDRANT_PORT: int = 6333
    QDRANT_API_KEY: Optional[str] = None
    QDRANT_COLLECTION_NAME: str = "rentzy_knowledge"
    QDRANT_PRODUCT_COLLECTION_NAME: str = "rentzy_product_images"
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
    OPENAI_API_KEY: Optional[str] = None
    LLM_MODEL_NAME: str = "gemini-3.5-flash-lite"
    LLM_FALLBACK_MODELS: list[str] = [
        "gemini-3.5-flash",
        "gemini-3.6-flash",
        "gemini-3.1-flash-lite",
    ]
    EMBEDDING_MODEL_NAME: str = "gemini-embedding-2"
    EMBEDDING_DIMENSION: int = 3072

    # Feature Flags
    ENABLE_PRODUCT_RECOMMENDATIONS: bool = False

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
