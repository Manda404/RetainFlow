"""Serving boundary for churn predictions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast

import pandas as pd

from retainflow.config import ChurnModelConfig
from retainflow.features.preprocessing import (
    CATEGORICAL_FEATURES,
    FEATURE_COLUMNS,
    NUMERIC_FEATURES,
)
from retainflow.schemas import ChurnPrediction, RiskLevel

ScoringMode = Literal["live", "persisted", "unavailable"]


@dataclass(frozen=True)
class FeatureContract:
    """Training/serving feature contract for CatBoost inference."""

    feature_names: list[str]
    feature_order: list[str]
    numeric_features: list[str]
    categorical_features: list[str]
    model_version: str | None
    preprocessing_version: str

    @classmethod
    def current(cls, model_version: str | None = None) -> FeatureContract:
        return cls(
            feature_names=list(FEATURE_COLUMNS),
            feature_order=list(FEATURE_COLUMNS),
            numeric_features=list(NUMERIC_FEATURES),
            categorical_features=list(CATEGORICAL_FEATURES),
            model_version=model_version,
            preprocessing_version="retainflow-preprocessing-v1",
        )

    def validate(self, frame: pd.DataFrame) -> None:
        missing = [feature for feature in self.feature_order if feature not in frame.columns]
        if missing:
            raise ValueError(f"Missing serving features: {', '.join(missing[:10])}")


class ChurnModelService:
    """Score churn explicitly from live artifacts or persisted model outputs."""

    def __init__(self, config: ChurnModelConfig) -> None:
        self.config = config
        self.feature_contract = FeatureContract.current(config.registered_model_name)

    def from_profile_row(self, row: pd.Series | dict[str, Any], customer_id: str) -> ChurnPrediction:
        """Return the persisted batch score embedded in the Customer360 profile."""
        probability = self._float_or_none(self._get(row, "churn_probability"))
        model_version = self._get(row, "model_version") or self._get(row, "mlflow_run_id")
        if probability is None:
            return ChurnPrediction(
                customer_id=customer_id,
                risk_level="UNKNOWN",
                model_name=self.config.registered_model_name,
                model_version=model_version,
                scoring_mode="unavailable",
                feature_contract_version=self.feature_contract.preprocessing_version,
                unavailable_reason="No persisted churn probability is available for this customer.",
            )
        return ChurnPrediction(
            customer_id=customer_id,
            churn_probability=probability,
            risk_level=cast(RiskLevel, self.config.thresholds.risk_level(probability)),
            model_name=self.config.registered_model_name,
            model_version=model_version,
            scoring_mode="persisted",
            prediction_timestamp=datetime.now(UTC),
            observation_date=str(self._get(row, "observation_date")) if self._get(row, "observation_date") else None,
            predicted_churn_label=self.config.thresholds.predicted_label(probability),
            feature_contract_version=self.feature_contract.preprocessing_version,
        )

    def live_score(self, features: pd.DataFrame, customer_id: str) -> ChurnPrediction:
        """Validate the feature contract and fail explicitly until artifacts are configured."""
        self.feature_contract.validate(features)
        return ChurnPrediction(
            customer_id=customer_id,
            risk_level="UNKNOWN",
            model_name=self.config.registered_model_name,
            model_version=self.feature_contract.model_version,
            scoring_mode="unavailable",
            feature_contract_version=self.feature_contract.preprocessing_version,
            unavailable_reason=(
                "Live CatBoost scoring requires persisted model and preprocessing artifacts; "
                "RetainFlow is currently configured for persisted batch scores."
            ),
        )

    @staticmethod
    def _get(row: pd.Series | dict[str, Any], key: str) -> Any:
        value = row.get(key) if hasattr(row, "get") else None
        try:
            if pd.isna(value):
                return None
        except (TypeError, ValueError):
            return value
        return value

    @staticmethod
    def _float_or_none(value: Any) -> float | None:
        if value is None:
            return None
        return float(value)
