"""Typed contracts and registry for backend-owned chatbot actions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field


ActionSource = Literal["llm", "ui", "resume", "heuristic"]
ActionStatus = Literal[
    "success",
    "requires_information",
    "failed",
    "service_unavailable",
]
PendingActionStatus = Literal[
    "waiting_for_information",
    "ready",
    "executing",
    "completed",
    "failed",
    "cancelled",
]


class ActionRequest(BaseModel):
    name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    source: ActionSource
    confidence: Optional[float] = None


class ActionResult(BaseModel):
    status: ActionStatus
    data: Dict[str, Any] = Field(default_factory=dict)
    missing_fields: List[str] = Field(default_factory=list)
    response_code: str
    response_mode: Literal["template", "llm"] = "template"
    actions: List[Dict[str, Any]] = Field(default_factory=list)
    reply_message: str = ""
    action_name: Optional[str] = None


class PendingAction(BaseModel):
    action_id: str = Field(default_factory=lambda: uuid4().hex)
    name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    missing_fields: List[str] = Field(default_factory=list)
    status: PendingActionStatus = "waiting_for_information"
    source: ActionSource
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


ActionHandler = Callable[[str, Dict[str, Any]], ActionResult]


@dataclass(frozen=True)
class ActionDefinition:
    name: str
    handler: ActionHandler
    required_fields: tuple[str, ...] = ()
    requires_verified_identity: bool = False
    response_mode: Literal["template", "llm"] = "template"
    allow_heuristic: bool = False
    allow_ui: bool = False
    display_text: str = ""


class ActionRegistry:
    """Allow-list of backend actions exposed to LLM and UI callers."""

    def __init__(self, definitions: Iterable[ActionDefinition] = ()):
        self._definitions: Dict[str, ActionDefinition] = {}
        for definition in definitions:
            self.register(definition)

    def register(self, definition: ActionDefinition) -> None:
        if definition.name in self._definitions:
            raise ValueError(f"Action đã được đăng ký: {definition.name}")
        self._definitions[definition.name] = definition

    def get(self, name: str) -> Optional[ActionDefinition]:
        return self._definitions.get(name)

    def require(self, name: str) -> ActionDefinition:
        definition = self.get(name)
        if definition is None:
            raise KeyError(name)
        return definition

    def names(self) -> tuple[str, ...]:
        return tuple(self._definitions)

