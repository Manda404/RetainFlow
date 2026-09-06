"""Structured context exchanged by RetainFlow agents."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

RiskLevel = Literal["LOW", "MEDIUM", "HIGH", "VERY_HIGH", "UNKNOWN"]
ScoringMode = Literal["live", "persisted", "unavailable"]


class IntentType(StrEnum):
    """Canonical routing intents supported by RetainFlow."""

    CUSTOMER_PROFILE = "customer_profile"
    CHURN_PREDICTION = "churn_prediction"
    CHURN_EXPLANATION = "churn_explanation"
    RETENTION_RECOMMENDATION = "retention_recommendation"
    EMAIL_DRAFT = "email_draft"
    SQL_ANALYSIS = "sql_analysis"
    KPI_ANALYSIS = "kpi_analysis"
    VISUALIZATION = "visualization"
    GENERAL_KNOWLEDGE = "general_knowledge"
    UNKNOWN = "unknown"


class RoutingDecision(BaseModel):
    """Typed result returned by the supervisor router."""

    intent: IntentType
    customer_id: str | None = None
    required_agents: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    confidence: float = 1.0
    mode: Literal["deterministic", "llm", "deterministic_override"] = "deterministic"
    reason: str | None = None


class ChurnPrediction(BaseModel):
    """Verified churn prediction returned by the model output layer."""

    customer_id: str
    churn_probability: float | None = None
    risk_level: RiskLevel = "UNKNOWN"
    model_version: str | None = None
    model_name: str | None = None
    scoring_mode: ScoringMode = "unavailable"
    prediction_timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    observation_date: str | None = None
    predicted_churn_label: bool | int | str | None = None
    feature_contract_version: str | None = None
    unavailable_reason: str | None = None


class CustomerProfile(BaseModel):
    """Core customer profile fields needed by agent workflows."""

    customer_id: str
    first_name: str | None = None
    last_name: str | None = None
    customer_segment: str | None = None
    region: str | None = None
    agency_name: str | None = None
    observation_date: str | None = None


class SHAPExplanation(BaseModel):
    """Model explanation context. Values describe contributions, not causality."""

    scope: Literal["customer", "global", "unavailable"] = "unavailable"
    customer_id: str | None = None
    model_version: str | None = None
    prediction_probability: float | None = None
    top_positive_contributors: list[dict[str, Any]] = Field(default_factory=list)
    top_negative_contributors: list[dict[str, Any]] = Field(default_factory=list)
    protective_factors: list[dict[str, Any]] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    unavailable_reason: str | None = None


class RetrievedDocument(BaseModel):
    """One grounded RAG source returned by the retriever."""

    document_id: str | None = None
    title: str | None = None
    path: str | None = None
    source: str | None = None
    score: float | None = None
    content: str | None = None
    preview: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetentionRecommendation(BaseModel):
    """Advisor-facing action separated by evidence category."""

    priority: RiskLevel = "UNKNOWN"
    recommended_action: str | None = None
    facts_from_data: list[str] = Field(default_factory=list)
    model_results: list[str] = Field(default_factory=list)
    knowledge_base_recommendations: list[str] = Field(default_factory=list)
    llm_suggestions: list[str] = Field(default_factory=list)
    policy_evidence: list[str] = Field(default_factory=list)


class ToolExecutionTrace(BaseModel):
    """Observed tool execution event."""

    tool: str
    status: Literal["completed", "failed", "skipped"]
    latency_ms: int | None = None
    error: str | None = None


class AgentExecutionTrace(BaseModel):
    """Observed agent execution event and the tools it really used."""

    agent: str
    status: Literal["completed", "failed", "skipped"]
    tools: list[ToolExecutionTrace] = Field(default_factory=list)
    latency_ms: int | None = None
    error: str | None = None


class AnalysisContext(BaseModel):
    """Shared state for one multi-agent analysis request."""

    request_id: str = Field(default_factory=lambda: uuid4().hex)
    user_query: str
    intent: IntentType = IntentType.UNKNOWN
    customer_id: str | None = None
    customer_profile: CustomerProfile | dict[str, Any] | None = None
    churn_prediction: ChurnPrediction | None = None
    shap_explanation: SHAPExplanation | None = None
    retrieved_documents: list[RetrievedDocument] = Field(default_factory=list)
    retention_recommendation: RetentionRecommendation | None = None
    generated_email: dict[str, Any] | None = None
    llm_reasoning: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    agents_used: list[str] = Field(default_factory=list)
    tools_used: list[str] = Field(default_factory=list)
    execution_order: list[str] = Field(default_factory=list)
    agent_traces: list[AgentExecutionTrace] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None
    latency_ms: int | None = None
    crewai_available: bool = False
    crewai_process: str | None = None

    def mark_completed(self) -> None:
        """Record completion time and latency."""
        completed_at = datetime.now(UTC)
        self.completed_at = completed_at
        self.latency_ms = int((completed_at - self.started_at).total_seconds() * 1000)
