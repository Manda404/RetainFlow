"""Evaluation dataset schemas and loaders."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from retainflow.config import PROJECT_ROOT


class AgentEvaluationCase(BaseModel):
    """Expected orchestration behavior for one natural-language request."""

    test_id: str
    query: str
    customer_id: str | None = None
    expected_intent: str | None = None
    expected_agents: list[str] = Field(default_factory=list)
    forbidden_agents: list[str] = Field(default_factory=list)
    expected_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    expected_output_fields: list[str] = Field(default_factory=list)
    expected_documents: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RAGEvaluationCase(BaseModel):
    """Expected retrieval behavior for one RAG query."""

    test_id: str
    query: str
    relevant_documents: list[str] = Field(default_factory=list)


def load_agent_cases(path: str | Path) -> list[AgentEvaluationCase]:
    """Load routing/tool/e2e cases from JSON."""
    return [AgentEvaluationCase(**item) for item in _load_json(path)]


def load_rag_cases(path: str | Path) -> list[RAGEvaluationCase]:
    """Load retrieval cases from JSON."""
    return [RAGEvaluationCase(**item) for item in _load_json(path)]


def dataset_path(name: str) -> Path:
    """Return a project-relative evaluation dataset path."""
    return PROJECT_ROOT / "evaluation" / "datasets" / name


def _load_json(path: str | Path) -> list[dict[str, Any]]:
    resolved = Path(path)
    if not resolved.is_absolute():
        resolved = PROJECT_ROOT / resolved
    return json.loads(resolved.read_text(encoding="utf-8"))
