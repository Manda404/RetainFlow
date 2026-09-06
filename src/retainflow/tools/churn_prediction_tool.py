"""Tool for reading verified churn model outputs."""

from __future__ import annotations

from typing import Any

import pandas as pd

from retainflow.config import ChurnModelConfig
from retainflow.modeling.churn_service import ChurnModelService
from retainflow.schemas import ChurnPrediction
from retainflow.tools.sql_tool import SQLQueryResult, SQLTool


class ChurnPredictionTool:
    """Return churn predictions from the persisted model output table."""

    def __init__(self, config: ChurnModelConfig, sql_tool: SQLTool | None = None) -> None:
        self.config = config
        self.sql_tool = sql_tool or SQLTool(config)
        self.model_service = ChurnModelService(config)

    def by_customer_id(self, customer_id: str) -> SQLQueryResult:
        """Load the latest persisted churn prediction for one customer."""
        return self.sql_tool.query(
            f"""
            SELECT
              customer_id,
              churn_probability,
              churn_risk_band,
              predicted_churn_label,
              mlflow_run_id,
              observation_date
            FROM {self.config.prediction_fqn}
            WHERE customer_id = :customer_id
            ORDER BY observation_date DESC NULLS LAST
            """,
            params={"customer_id": customer_id},
            limit=1,
        )

    def from_profile_row(self, row: pd.Series | dict[str, Any], customer_id: str) -> ChurnPrediction:
        """Build a structured prediction from already loaded Customer360 data."""
        return self.model_service.from_profile_row(row, customer_id)

    def risk_level(self, probability: float | None) -> str:
        """Classify risk using central configured thresholds."""
        if probability is None:
            return "UNKNOWN"
        return self.config.thresholds.risk_level(probability)
