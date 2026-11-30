"""Backward-compatible names for the canonical agent tool contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from app.core.tools import (
    ToolCall,
    ToolDefinition,
    ToolRegistry,
    ToolResult,
    ToolSource,
    ToolStatus,
)


ActionSource = ToolSource
ActionStatus = ToolStatus
ActionRequest = ToolCall
ActionResult = ToolResult
ActionDefinition = ToolDefinition
ActionRegistry = ToolRegistry

PendingActionStatus = Literal[
    "waiting_for_information",
    "ready",
    "executing",
    "completed",
    "failed",
    "cancelled",
]


class PendingAction(BaseModel):
    action_id: str = Field(default_factory=lambda: uuid4().hex)
    name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    missing_fields: List[str] = Field(default_factory=list)
    status: PendingActionStatus = "waiting_for_information"
    source: ActionSource
    # True keeps persisted pre-field pending consultations resumable; new
    # requests always set this field explicitly from backend policy.
    user_confirmed: bool = True
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
