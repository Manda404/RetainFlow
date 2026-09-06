"""Agent that exposes verified churn model predictions."""

from __future__ import annotations

import pandas as pd

from retainflow.agents.activity import activity_item
from retainflow.agents.base import AgentResponse
from retainflow.config import ChurnModelConfig
from retainflow.tools.churn_prediction_tool import ChurnPredictionTool


class ChurnPredictionAgent:
    """Interpret churn predictions produced by the real model pipeline."""

    def __init__(
        self,
        config: ChurnModelConfig,
        prediction_tool: ChurnPredictionTool | None = None,
    ) -> None:
        self.config = config
        self.prediction_tool = prediction_tool or ChurnPredictionTool(config)

    def from_profile(self, profile: pd.DataFrame, customer_id: str) -> AgentResponse:
        """Return the latest prediction from a Customer360/profile row."""
        if profile.empty:
            return AgentResponse(
                agent_name="ChurnPredictionAgent",
                answer=f"No churn prediction can be loaded because {customer_id} was not found.",
                metadata={"prediction": None},
                business_type="risk_explanation",
            )

        prediction = self.prediction_tool.from_profile_row(profile.iloc[0], customer_id)
        if prediction.churn_probability is None:
            answer = f"Aucune prediction de churn disponible pour {customer_id}."
            status = "skipped"
        else:
            answer = (
                f"le modele estime une probabilite de churn de "
                f"{prediction.churn_probability * 100:.0f}% pour {customer_id}."
            )
            status = "completed"
        return AgentResponse(
            agent_name="ChurnPredictionAgent",
            answer=answer,
            data=prediction.model_dump(mode="json"),
            metadata={
                "prediction": prediction.model_dump(mode="json"),
                "activity": [
                    activity_item(
                        id="step_1",
                        agent="ChurnPredictionAgent",
                        tool="ChurnPredictionTool",
                        business_label="Churn Prediction",
                        status=status,
                        summary=answer,
                        details=prediction.model_dump(mode="json"),
                    )
                ],
            },
            business_type="risk_explanation",
        )
