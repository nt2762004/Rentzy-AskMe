"""Canonical contracts for backend-controlled AI agent tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Literal, Optional, Type
from uuid import uuid4

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


ToolSource = Literal["llm", "ui", "resume", "heuristic", "internal"]
ToolStatus = Literal[
    "success", "requires_information", "rejected", "service_unavailable", "failed"
]
ToolCategory = Literal["catalog", "support", "guidance", "internal"]


class ToolInput(BaseModel):
    """Strict base class for every public tool input schema."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EmptyToolInput(ToolInput):
    pass


class ToolCallCandidate(BaseModel):
    """Untrusted tool proposal emitted by the classifier/planner."""

    name: str = Field(min_length=1, max_length=80)
    arguments: Dict[str, Any] = Field(default_factory=dict)


class ToolCall(ToolCallCandidate):
    """A backend-auditable request to execute one registered tool."""

    call_id: str = Field(default_factory=lambda: uuid4().hex)
    source: ToolSource
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class ToolExecutionContext(BaseModel):
    """Backend-owned execution metadata that a model cannot provide."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    call_id: str
    source: ToolSource
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    deadline: float
    user_confirmed: bool = False
    verified_identity: Dict[str, Any] = Field(default_factory=dict, repr=False)
    grounded_product_ids: FrozenSet[str] = Field(default_factory=frozenset, repr=False)

    def remaining_seconds(self) -> float:
        """Return the remaining monotonic deadline budget."""

        import time

        return max(0.0, self.deadline - time.monotonic())


class ToolResult(BaseModel):
    """Structured, authoritative result returned by a backend tool."""

    model_config = ConfigDict(populate_by_name=True)

    status: ToolStatus
    data: Dict[str, Any] = Field(default_factory=dict)
    missing_fields: List[str] = Field(default_factory=list)
    response_code: str
    response_mode: Literal["template", "llm"] = "llm"
    ui_actions: List[Dict[str, Any]] = Field(
        default_factory=list,
        validation_alias=AliasChoices("ui_actions", "actions"),
    )
    reply_message: str = ""
    tool_name: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("tool_name", "action_name"),
    )
    call_id: Optional[str] = None
    provider: Optional[str] = None
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    duration_ms: Optional[float] = Field(default=None, ge=0.0)

    @property
    def actions(self) -> List[Dict[str, Any]]:
        """Compatibility view for the existing public ChatResponse contract."""

        return self.ui_actions

    @property
    def action_name(self) -> Optional[str]:
        return self.tool_name

    @action_name.setter
    def action_name(self, value: Optional[str]) -> None:
        self.tool_name = value


ToolHandler = Callable[[ToolExecutionContext, ToolInput], ToolResult]


TOOL_ERROR_CODES = frozenset(
    {
        "TOOL_NOT_REGISTERED",
        "TOOL_SOURCE_NOT_ALLOWED",
        "TOOL_ARGUMENTS_INVALID",
        "TOOL_CONFIRMATION_REQUIRED",
        "TOOL_IDENTITY_REQUIRED",
        "TOOL_TIMEOUT",
        "TOOL_PROVIDER_UNAVAILABLE",
        "TOOL_EXECUTION_FAILED",
    }
)


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_model: Type[ToolInput]
    handler: ToolHandler
    allowed_sources: FrozenSet[ToolSource]
    category: ToolCategory
    side_effect: bool = False
    requires_verified_identity: bool = False
    requires_confirmation: bool = False
    timeout_seconds: float = 10.0
    display_text: str = ""
    required_fields: tuple[str, ...] = field(default_factory=tuple)
    response_mode: Literal["template", "llm"] = "llm"


class ToolRegistry:
    """Single source of truth for tool policy, schema, and handlers."""

    def __init__(self, definitions: Iterable[ToolDefinition] = ()) -> None:
        self._definitions: Dict[str, ToolDefinition] = {}
        for definition in definitions:
            self.register(definition)

    def register(self, definition: ToolDefinition) -> None:
        if definition.name in self._definitions:
            raise ValueError(f"Tool already registered: {definition.name}")
        self._definitions[definition.name] = definition

    def get(self, name: str) -> Optional[ToolDefinition]:
        return self._definitions.get(name)

    def require(self, name: str) -> ToolDefinition:
        definition = self.get(name)
        if definition is None:
            raise KeyError(name)
        return definition

    def names(self, *, source: Optional[ToolSource] = None) -> tuple[str, ...]:
        return tuple(
            name
            for name, definition in self._definitions.items()
            if source is None or source in definition.allowed_sources
        )

    def planner_catalog(self, source: ToolSource = "llm") -> List[Dict[str, Any]]:
        """Expose schemas only for tools the given planner is allowed to call."""

        return [
            {
                "name": definition.name,
                "description": definition.description,
                "input_schema": definition.input_model.model_json_schema(),
            }
            for definition in self._definitions.values()
            if source in definition.allowed_sources and definition.category != "internal"
        ]
