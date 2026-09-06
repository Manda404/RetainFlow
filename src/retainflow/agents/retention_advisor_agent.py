"""Agent that explains the next best retention actions."""

from __future__ import annotations

from typing import Any

import pandas as pd

from retainflow.agents.activity import activity_item
from retainflow.agents.base import AgentResponse
from retainflow.config import ChurnModelConfig
from retainflow.schemas import ChurnPrediction, RetentionRecommendation, RetrievedDocument
from retainflow.tools.retention_tool import RetentionTool


class RetentionAdvisorAgent:
    """Read RetainFlow priority outputs and produce advisor-facing summaries."""

    def __init__(self, config: ChurnModelConfig, retention_tool: RetentionTool | None = None) -> None:
        self.config = config
        self.retention_tool = retention_tool or RetentionTool(config)

    def top_clients(self, limit: int = 5) -> AgentResponse:
        """Return the most urgent customers with business action context."""
        result = self.retention_tool.top_priority_clients(limit=limit)
        return AgentResponse(
            agent_name="RetentionAdvisorAgent",
            answer=f"{result.row_count} priority customers identified for retention action.",
            data=result.dataframe,
            metadata={
                "sql": result.sql,
                "row_count": result.row_count,
                "activity": [
                    activity_item(
                        id="step_1",
                        agent="RetentionAdvisorAgent",
                        tool="RetentionTool",
                        business_label="Priority Customers",
                        status="completed",
                        summary=f"Retrieved {result.row_count} priority customers.",
                        details={"rows": result.row_count, "sql": result.sql},
                    )
                ],
            },
            business_type="customer_ranking",
        )

    def top_recommendations(self, limit: int = 5) -> AgentResponse:
        """Return the top human-reviewable recommendations."""
        result = self.retention_tool.top_recommendations(limit=limit)
        return AgentResponse(
            agent_name="RetentionAdvisorAgent",
            answer=f"{result.row_count} retention recommendations ready for human review.",
            data=result.dataframe,
            metadata={
                "sql": result.sql,
                "row_count": result.row_count,
                "activity": [
                    activity_item(
                        id="step_1",
                        agent="RetentionAdvisorAgent",
                        tool="RetentionTool",
                        business_label="Retention Recommendations",
                        status="completed",
                        summary=f"Retrieved {result.row_count} retention recommendations.",
                        details={"rows": result.row_count, "sql": result.sql},
                    )
                ],
            },
            business_type="retention_strategy",
        )

    def recommend_from_context(
        self,
        *,
        profile: pd.DataFrame,
        prediction: ChurnPrediction | None,
        documents: list[RetrievedDocument],
    ) -> RetentionRecommendation:
        """Build one customer recommendation from verified context already loaded by the crew."""
        row = profile.iloc[0]
        facts = self._facts(row)
        model_results = []
        if prediction and prediction.churn_probability is not None:
            model_results.append(
                f"Probabilite de churn: {prediction.churn_probability * 100:.0f}% ({prediction.risk_level})."
            )
        kb_recommendations = [f"{doc.title}: {doc.preview}" for doc in documents if doc.title and doc.preview]
        action = self._first_present(row, ["next_best_step", "advisor_message", "recommended_action_type"])
        if not action and kb_recommendations:
            action = kb_recommendations[0]
        return RetentionRecommendation(
            priority=prediction.risk_level if prediction else "UNKNOWN",
            recommended_action=action or "Faire revoir ce client par un conseiller retention.",
            facts_from_data=facts,
            model_results=model_results,
            knowledge_base_recommendations=kb_recommendations,
            llm_suggestions=["Verifier l'eligibilite commerciale avant toute offre."] if kb_recommendations else [],
            policy_evidence=["RetentionAdvisorAgent used Customer360, prediction, and retrieved documents."],
        )

    @staticmethod
    def _facts(row: pd.Series) -> list[str]:
        facts = []
        fields = {
            "complaints_6m": "reclamations sur 6 mois",
            "payment_incidents_6m": "incidents de paiement sur 6 mois",
            "avg_satisfaction_score_12m": "satisfaction moyenne 12 mois",
            "renewal_days_min": "jours avant renouvellement",
            "days_since_last_contact": "jours depuis le dernier contact",
        }
        for key, label in fields.items():
            value = row.get(key)
            if value is not None and not pd.isna(value):
                facts.append(f"{label}: {value}")
        return facts

    @staticmethod
    def _first_present(row: pd.Series, keys: list[str]) -> str | None:
        for key in keys:
            value: Any = row.get(key)
            if value is not None and not pd.isna(value) and str(value).strip():
                return str(value)
        return None
