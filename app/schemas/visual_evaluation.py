"""Request/response contracts for the visual retrieval benchmark API."""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class VisualEvaluationCaseCreate(BaseModel):
    query_image_url: HttpUrl
    expected_product_id: Optional[str] = Field(default=None, max_length=100)
    expected_brand_id: Optional[str] = Field(default=None, max_length=100)
    expected_brand_name: Optional[str] = Field(default=None, max_length=255)
    case_type: str = Field(default="catalog_original", min_length=2, max_length=50)
    source: str = Field(default="manual", min_length=2, max_length=100)
    notes: Optional[str] = None

    @model_validator(mode="after")
    def validate_expected_identity(self):
        if self.case_type != "not_in_catalog" and not self.expected_product_id:
            raise ValueError("expected_product_id is required unless case_type=not_in_catalog")
        return self


class VisualEvaluationCaseUpdate(BaseModel):
    expected_product_id: Optional[str] = Field(default=None, max_length=100)
    expected_brand_id: Optional[str] = Field(default=None, max_length=100)
    expected_brand_name: Optional[str] = Field(default=None, max_length=255)
    case_type: Optional[str] = Field(default=None, min_length=2, max_length=50)
    source: Optional[str] = Field(default=None, min_length=2, max_length=100)
    notes: Optional[str] = None
    is_active: Optional[bool] = None


class VisualEvaluationCaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    query_image_url: str
    expected_product_id: Optional[str]
    expected_brand_id: Optional[str]
    expected_brand_name: Optional[str]
    case_type: str
    source: str
    notes: Optional[str]
    is_active: bool
    created_at: datetime
    updated_at: datetime
