"""Deterministic evaluators for RetainFlow's agentic architecture."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    log_loss,
    precision_score,
    recall_score,
    roc_auc_score,
)

from retainflow.evaluation.agentic.cases import AgentEvaluationCase, RAGEvaluationCase
from retainflow.rag import StrategyRetriever

NOT_AVAILABLE = "NOT_AVAILABLE"


@dataclass(frozen=True)
class CaseResult:
    """One evaluated case with pass/fail details."""

    test_id: str
    passed: bool
    metrics: dict[str, float | str]
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgenticEvaluationReport:
    """Aggregated evaluation report."""

    summary: dict[str, float | str]
    cases: list[CaseResult]


class RoutingEvaluator:
    """Evaluate supervisor intent and agent selection from structured traces."""

    def evaluate(self, cases: list[AgentEvaluationCase], traces: dict[str, dict[str, Any]]) -> AgenticEvaluationReport:
        results = [self.evaluate_case(case, traces.get(case.test_id, {})) for case in cases]
        return AgenticEvaluationReport(summary=self._summary(results), cases=results)

    def evaluate_case(self, case: AgentEvaluationCase, trace: dict[str, Any]) -> CaseResult:
        actual_agents = set(trace.get("agents_used", []))
        expected_agents = set(case.expected_agents)
        forbidden_agents = set(case.forbidden_agents)
        missing = sorted(expected_agents - actual_agents)
        unnecessary = sorted(actual_agents & forbidden_agents)
        true_positive = len(expected_agents & actual_agents)
        precision = _ratio(true_positive, len(actual_agents)) if actual_agents else float(not expected_agents)
        recall = _ratio(true_positive, len(expected_agents)) if expected_agents else 1.0
        f1 = _f1(precision, recall)
        intent_pass = case.expected_intent is None or trace.get("intent") == case.expected_intent
        passed = intent_pass and not missing and not unnecessary
        return CaseResult(
            test_id=case.test_id,
            passed=passed,
            metrics={
                "intent_accuracy": 1.0 if intent_pass else 0.0,
                "agent_precision": precision,
                "agent_recall": recall,
                "agent_f1": f1,
                "unnecessary_agent_call_rate": _ratio(len(unnecessary), max(len(actual_agents), 1)),
                "missing_agent_rate": _ratio(len(missing), max(len(expected_agents), 1)),
            },
            details={
                "expected_intent": case.expected_intent,
                "actual_intent": trace.get("intent"),
                "expected_agents": case.expected_agents,
                "actual_agents": sorted(actual_agents),
                "missing_agents": missing,
                "unnecessary_agents": unnecessary,
            },
        )

    @staticmethod
    def _summary(results: list[CaseResult]) -> dict[str, float | str]:
        return {
            "routing_accuracy": _mean([result.metrics["intent_accuracy"] for result in results]),
            "agent_precision": _mean([result.metrics["agent_precision"] for result in results]),
            "agent_recall": _mean([result.metrics["agent_recall"] for result in results]),
            "agent_f1": _mean([result.metrics["agent_f1"] for result in results]),
            "unnecessary_agent_call_rate": _mean([result.metrics["unnecessary_agent_call_rate"] for result in results]),
            "missing_agent_rate": _mean([result.metrics["missing_agent_rate"] for result in results]),
        }


class ToolEvaluator:
    """Evaluate tool selection and tool-call status from activity traces."""

    def evaluate(self, cases: list[AgentEvaluationCase], traces: dict[str, dict[str, Any]]) -> AgenticEvaluationReport:
        results = [self.evaluate_case(case, traces.get(case.test_id, {})) for case in cases]
        return AgenticEvaluationReport(summary=self._summary(results), cases=results)

    def evaluate_case(self, case: AgentEvaluationCase, trace: dict[str, Any]) -> CaseResult:
        activity = trace.get("activity", [])
        actual_tools = set(trace.get("tools_used", []))
        if not actual_tools:
            actual_tools = {item.get("tool") for item in activity if item.get("tool")}
        expected_tools = set(case.expected_tools)
        forbidden_tools = set(case.forbidden_tools)
        missing = sorted(expected_tools - actual_tools)
        redundant = sorted(actual_tools & forbidden_tools)
        failed = [item for item in activity if item.get("tool") and item.get("status") == "failed"]
        successful = [item for item in activity if item.get("tool") and item.get("status") in {"completed", "skipped"}]
        selection_pass = not missing and not redundant
        success_rate = _ratio(len(successful), len(successful) + len(failed))
        return CaseResult(
            test_id=case.test_id,
            passed=selection_pass and not failed,
            metrics={
                "tool_selection_accuracy": 1.0 if selection_pass else 0.0,
                "tool_call_success_rate": success_rate,
                "invalid_tool_call_rate": _ratio(len(redundant), max(len(actual_tools), 1)),
                "missing_tool_call_rate": _ratio(len(missing), max(len(expected_tools), 1)),
                "redundant_tool_call_rate": _ratio(len(redundant), max(len(actual_tools), 1)),
            },
            details={
                "expected_tools": case.expected_tools,
                "actual_tools": sorted(actual_tools),
                "missing_tools": missing,
                "redundant_tools": redundant,
                "failed_tools": [item.get("tool") for item in failed],
            },
        )

    @staticmethod
    def _summary(results: list[CaseResult]) -> dict[str, float | str]:
        return {
            "tool_selection_accuracy": _mean([result.metrics["tool_selection_accuracy"] for result in results]),
            "tool_call_success_rate": _mean([result.metrics["tool_call_success_rate"] for result in results]),
            "invalid_tool_call_rate": _mean([result.metrics["invalid_tool_call_rate"] for result in results]),
            "missing_tool_call_rate": _mean([result.metrics["missing_tool_call_rate"] for result in results]),
            "redundant_tool_call_rate": _mean([result.metrics["redundant_tool_call_rate"] for result in results]),
        }


class RAGEvaluator:
    """Evaluate retrieval independently from final-answer generation."""

    def __init__(self, retriever: StrategyRetriever, top_k: int = 5) -> None:
        self.retriever = retriever
        self.top_k = top_k

    def evaluate(self, cases: list[RAGEvaluationCase]) -> AgenticEvaluationReport:
        results = [self.evaluate_case(case) for case in cases]
        return AgenticEvaluationReport(summary=self._summary(results), cases=results)

    def evaluate_case(self, case: RAGEvaluationCase) -> CaseResult:
        retrieved = self.retriever.corrective_search(case.query, top_k=self.top_k).results
        actual_ids = [item.document_id for item in retrieved]
        relevant = set(case.relevant_documents)
        hits = [document_id for document_id in actual_ids if document_id in relevant]
        precision = _ratio(len(hits), len(actual_ids))
        recall = _ratio(len(hits), len(relevant))
        hit_rate = 1.0 if hits else 0.0
        mrr = _mrr(actual_ids, relevant)
        ndcg = _ndcg(actual_ids, relevant)
        return CaseResult(
            test_id=case.test_id,
            passed=hit_rate == 1.0,
            metrics={
                f"precision_at_{self.top_k}": precision,
                f"recall_at_{self.top_k}": recall,
                f"hit_rate_at_{self.top_k}": hit_rate,
                "mrr": mrr,
                "ndcg": ndcg,
                "context_precision": precision,
                "context_recall": recall,
            },
            details={
                "query": case.query,
                "expected_documents": case.relevant_documents,
                "retrieved_documents": actual_ids,
            },
        )

    def _summary(self, results: list[CaseResult]) -> dict[str, float | str]:
        key_precision = f"precision_at_{self.top_k}"
        key_recall = f"recall_at_{self.top_k}"
        key_hit = f"hit_rate_at_{self.top_k}"
        return {
            key_precision: _mean([result.metrics[key_precision] for result in results]),
            key_recall: _mean([result.metrics[key_recall] for result in results]),
            key_hit: _mean([result.metrics[key_hit] for result in results]),
            "mrr": _mean([result.metrics["mrr"] for result in results]),
            "ndcg": _mean([result.metrics["ndcg"] for result in results]),
            "context_precision": _mean([result.metrics["context_precision"] for result in results]),
            "context_recall": _mean([result.metrics["context_recall"] for result in results]),
        }


class EndToEndEvaluator:
    """Evaluate cross-step consistency for full agent traces."""

    def evaluate(self, cases: list[AgentEvaluationCase], traces: dict[str, dict[str, Any]]) -> AgenticEvaluationReport:
        results = [self.evaluate_case(case, traces.get(case.test_id, {})) for case in cases]
        return AgenticEvaluationReport(summary=self._summary(results), cases=results)

    def evaluate_case(self, case: AgentEvaluationCase, trace: dict[str, Any]) -> CaseResult:
        routing = RoutingEvaluator().evaluate_case(case, trace)
        tools = ToolEvaluator().evaluate_case(case, trace)
        actual_documents = {item.get("document_id") for item in trace.get("sources", []) if item.get("document_id")}
        expected_documents = set(case.expected_documents)
        document_hits = len(actual_documents & expected_documents)
        rag_score = _ratio(document_hits, len(expected_documents)) if expected_documents else 1.0
        output_fields = self._available_output_fields(trace)
        missing_fields = sorted(set(case.expected_output_fields) - output_fields)
        output_score = 1.0 if not missing_fields else 0.0
        errors = trace.get("errors", [])
        passed = routing.passed and tools.passed and rag_score == 1.0 and output_score == 1.0 and not errors
        return CaseResult(
            test_id=case.test_id,
            passed=passed,
            metrics={
                "routing_score": routing.metrics["agent_f1"],
                "tool_score": tools.metrics["tool_selection_accuracy"],
                "rag_score": rag_score,
                "output_field_score": output_score,
                "groundedness_score": 1.0 if trace.get("churn_probability") is not None and trace.get("recommended_action") else 0.0,
                "error_rate": 1.0 if errors else 0.0,
            },
            details={
                "routing": routing.details,
                "tools": tools.details,
                "expected_documents": case.expected_documents,
                "actual_documents": sorted(actual_documents),
                "missing_output_fields": missing_fields,
                "latency_ms": trace.get("latency_ms"),
                "errors": errors,
            },
        )

    @staticmethod
    def _summary(results: list[CaseResult]) -> dict[str, float | str]:
        return {
            "routing_score": _mean([result.metrics["routing_score"] for result in results]),
            "tool_score": _mean([result.metrics["tool_score"] for result in results]),
            "rag_score": _mean([result.metrics["rag_score"] for result in results]),
            "groundedness_score": _mean([result.metrics["groundedness_score"] for result in results]),
            "error_rate": _mean([result.metrics["error_rate"] for result in results]),
        }

    @staticmethod
    def _available_output_fields(trace: dict[str, Any]) -> set[str]:
        fields = {key for key, value in trace.items() if value not in (None, [], {})}
        if trace.get("churn_prediction"):
            fields.update(trace["churn_prediction"].keys())
        if trace.get("customer_profile"):
            fields.update(trace["customer_profile"].keys())
        return fields


class TraceQualityEvaluator:
    """Evaluate final response grounding from trace metadata without judging hidden CoT."""

    def evaluate(self, traces: dict[str, dict[str, Any]]) -> dict[str, float | str]:
        if not traces:
            return {
                "groundedness": NOT_AVAILABLE,
                "unsupported_claim_rate": NOT_AVAILABLE,
                "hallucination_rate": NOT_AVAILABLE,
            }
        unsupported = 0
        grounded = 0
        for trace in traces.values():
            answer = str(trace.get("answer", "")).lower()
            has_verified_prediction = trace.get("churn_probability") is not None
            has_sources = bool(trace.get("sources"))
            has_recommendation = bool(trace.get("recommended_action"))
            if has_verified_prediction or has_sources or has_recommendation or trace.get("errors"):
                grounded += 1
            if "25 %" in answer and not has_sources:
                unsupported += 1
        total = len(traces)
        return {
            "groundedness": _ratio(grounded, total),
            "unsupported_claim_rate": _ratio(unsupported, total),
            "hallucination_rate": _ratio(unsupported, total),
        }


class ChurnModelArtifactEvaluator:
    """Evaluate persisted churn probabilities independently from agent behavior."""

    def __init__(self, threshold: float) -> None:
        self.threshold = threshold

    def evaluate_csv(
        self,
        path: str | Path,
        *,
        label_column: str = "churn_label",
        probability_column: str = "churn_probability",
    ) -> dict[str, float | str | list[list[int]]]:
        resolved = Path(path)
        if not resolved.exists():
            return {"status": NOT_AVAILABLE, "reason": f"Missing labelled file: {resolved}"}
        frame = pd.read_csv(resolved)
        if label_column not in frame.columns or probability_column not in frame.columns:
            return {
                "status": NOT_AVAILABLE,
                "reason": f"Required columns missing: {label_column}, {probability_column}",
            }
        valid = frame[[label_column, probability_column]].dropna()
        if valid.empty or valid[label_column].nunique() < 2:
            return {"status": NOT_AVAILABLE, "reason": "Need at least two classes with probabilities."}
        y_true = valid[label_column].astype(int)
        probabilities = valid[probability_column].astype(float).clip(0, 1)
        predictions = (probabilities >= self.threshold).astype(int)
        matrix = confusion_matrix(y_true, predictions, labels=[0, 1])
        top_k_metrics = self._top_k(y_true, probabilities, share=0.10)
        return {
            "status": "AVAILABLE",
            "rows": int(len(valid)),
            "roc_auc": round(float(roc_auc_score(y_true, probabilities)), 4),
            "pr_auc": round(float(average_precision_score(y_true, probabilities)), 4),
            "precision": round(float(precision_score(y_true, predictions, zero_division=0)), 4),
            "recall": round(float(recall_score(y_true, predictions, zero_division=0)), 4),
            "f1": round(float(f1_score(y_true, predictions, zero_division=0)), 4),
            "log_loss": round(float(log_loss(y_true, probabilities)), 4),
            "brier_score": round(float(brier_score_loss(y_true, probabilities)), 4),
            "confusion_matrix": matrix.astype(int).tolist(),
            **top_k_metrics,
        }

    @staticmethod
    def _top_k(y_true: pd.Series, probabilities: pd.Series, share: float) -> dict[str, float]:
        frame = pd.DataFrame({"label": y_true.to_numpy(), "probability": probabilities.to_numpy()})
        k = max(int(len(frame) * share), 1)
        top = frame.sort_values("probability", ascending=False).head(k)
        churners = max(int(frame["label"].sum()), 1)
        captured = int(top["label"].sum())
        baseline_rate = float(frame["label"].mean())
        top_rate = float(top["label"].mean())
        return {
            "recall_at_top_10_pct": round(captured / churners, 4),
            "lift_at_top_10_pct": round(top_rate / baseline_rate, 4) if baseline_rate else 0.0,
        }


def latency_summary(latencies_ms: list[int | float]) -> dict[str, float | str]:
    """Return P50/P95/P99, or NOT_AVAILABLE when no live latency was measured."""
    if not latencies_ms:
        return {"latency_p50_ms": NOT_AVAILABLE, "latency_p95_ms": NOT_AVAILABLE, "latency_p99_ms": NOT_AVAILABLE}
    values = sorted(float(value) for value in latencies_ms)
    return {
        "latency_p50_ms": _percentile(values, 50),
        "latency_p95_ms": _percentile(values, 95),
        "latency_p99_ms": _percentile(values, 99),
    }


def _ratio(numerator: int | float, denominator: int | float) -> float:
    return 0.0 if denominator == 0 else round(float(numerator) / float(denominator), 4)


def _f1(precision: float, recall: float) -> float:
    return _ratio(2 * precision * recall, precision + recall) if precision + recall else 0.0


def _mean(values: list[float | str]) -> float | str:
    numeric = [float(value) for value in values if isinstance(value, int | float)]
    return round(statistics.mean(numeric), 4) if numeric else NOT_AVAILABLE


def _mrr(actual_ids: list[str], relevant: set[str]) -> float:
    for index, document_id in enumerate(actual_ids, start=1):
        if document_id in relevant:
            return round(1 / index, 4)
    return 0.0


def _ndcg(actual_ids: list[str], relevant: set[str]) -> float:
    dcg = 0.0
    for index, document_id in enumerate(actual_ids, start=1):
        if document_id in relevant:
            dcg += 1 / math.log2(index + 1)
    ideal_hits = min(len(relevant), len(actual_ids))
    ideal_dcg = sum(1 / math.log2(index + 1) for index in range(1, ideal_hits + 1))
    return round(dcg / ideal_dcg, 4) if ideal_dcg else 0.0


def _percentile(values: list[float], percentile: int) -> float:
    if not values:
        return 0.0
    index = (len(values) - 1) * percentile / 100
    lower = math.floor(index)
    upper = math.ceil(index)
    if lower == upper:
        return round(values[int(index)], 2)
    return round(values[lower] + (values[upper] - values[lower]) * (index - lower), 2)
