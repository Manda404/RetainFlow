"""Run deterministic RetainFlow agentic evaluations and write reports."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pandas as pd

from retainflow.agents.base import AgentResponse
from retainflow.config import PROJECT_ROOT, load_churn_model_config
from retainflow.crews import RetentionCrewOrchestrator
from retainflow.evaluation.agentic.cases import dataset_path, load_agent_cases, load_rag_cases
from retainflow.evaluation.agentic.evaluators import (
    ChurnModelArtifactEvaluator,
    EndToEndEvaluator,
    RAGEvaluator,
    RoutingEvaluator,
    ToolEvaluator,
    TraceQualityEvaluator,
    latency_summary,
)
from retainflow.rag import StrategyRetriever


class FixtureCustomerProfileAgent:
    """Deterministic Customer360 double used for fast agentic evaluation."""

    def by_customer_id(self, customer_id: str) -> AgentResponse:
        if customer_id != "CUST_045821":
            return AgentResponse("CustomerProfileAgent", f"No profile found for {customer_id}.", pd.DataFrame(), {"row_count": 0})
        frame = pd.DataFrame(
            {
                "customer_id": [customer_id],
                "first_name": ["Camille"],
                "last_name": ["Bernard"],
                "customer_segment": ["HIGH_VALUE"],
                "region": ["Ile-de-France"],
                "churn_probability": [0.81],
                "churn_risk_band": ["VERY_HIGH"],
                "predicted_churn_label": [1],
                "mlflow_run_id": ["fixture-model-run"],
                "price_sensitivity_score": [0.91],
                "avg_satisfaction_score_12m": [2.1],
                "payment_incidents_6m": [2],
                "complaints_6m": [1],
                "renewal_days_min": [24],
                "days_since_last_contact": [120],
                "total_annual_premium": [2140.0],
                "recommended_channel": ["PHONE"],
                "recommended_offer": ["Revue de contrat et avantage fidelite si eligible"],
                "advisor_message": ["Contacter le client sous 48h avec une revue de contrat orientee valeur."],
                "next_best_step": ["Planifier un appel conseiller sous 48h."],
                "action_reason": ["risque eleve, incidents de paiement et satisfaction faible"],
            }
        )
        return AgentResponse("CustomerProfileAgent", f"Latest customer profile loaded for {customer_id}.", frame, {"row_count": 1, "sql": "fixture"})


class NoLLMReasoningAgent:
    enabled = False
    provider = "fixture"
    model = "none"

    def explain_customer_risk(self, **_: Any):
        return None


def run(output_dir: Path) -> dict[str, Any]:
    """Execute fast local evaluation suites and persist reports."""
    config = load_churn_model_config("config/churn_model.yml")
    routing_cases = load_agent_cases(dataset_path("routing_cases.json"))
    e2e_cases = load_agent_cases(dataset_path("end_to_end_cases.json"))
    rag_cases = load_rag_cases(dataset_path("rag_cases.json"))
    orchestrator = RetentionCrewOrchestrator(
        config,
        customer_profile_agent=FixtureCustomerProfileAgent(),
        llm_reasoning_agent=NoLLMReasoningAgent(),
    )
    traces: dict[str, dict[str, Any]] = {}
    for case in [*routing_cases, *e2e_cases]:
        response = orchestrator.answer(case.query, limit=5)
        trace = dict(response.metadata)
        trace["answer"] = response.answer
        traces[case.test_id] = trace

    routing_report = RoutingEvaluator().evaluate(routing_cases, traces)
    tool_report = ToolEvaluator().evaluate(routing_cases, traces)
    e2e_report = EndToEndEvaluator().evaluate(e2e_cases, traces)
    rag_report = RAGEvaluator(StrategyRetriever(PROJECT_ROOT / "data/docs/strategy_marketing"), top_k=5).evaluate(rag_cases)
    trace_quality = TraceQualityEvaluator().evaluate(traces)
    churn_metrics = ChurnModelArtifactEvaluator(config.prediction_threshold).evaluate_csv(
        PROJECT_ROOT / "data/raw/retainflow_csv/churn_label.csv"
    )
    latencies = [trace.get("latency_ms") for trace in traces.values() if isinstance(trace.get("latency_ms"), int | float)]

    payload = {
        "audit": audit_payload(),
        "routing": _report_dict(routing_report),
        "tools": _report_dict(tool_report),
        "rag": _report_dict(rag_report),
        "end_to_end": _report_dict(e2e_report),
        "churn_model": churn_metrics,
        "agent_response": trace_quality,
        "performance": latency_summary(latencies),
        "cost": {
            "llm_calls_per_request": "NOT_AVAILABLE",
            "tokens_per_request": "NOT_AVAILABLE",
            "token_cost": "NOT_AVAILABLE",
            "reason": "The current local traces do not include provider token usage.",
        },
        "demo": {
            "test_id": "E001",
            "trace": traces.get("E001"),
            "evaluation": e2e_report.cases[0].details if e2e_report.cases else {},
        },
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "agentic_evaluation_report.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (output_dir / "agentic_evaluation_report.md").write_text(render_markdown(payload), encoding="utf-8")
    return payload


def audit_payload() -> dict[str, Any]:
    """Static audit of evaluable RetainFlow architecture elements."""
    return {
        "agents": [
            "SupervisorAgent",
            "CustomerProfileAgent",
            "ChurnPredictionAgent",
            "ExplainabilityAgent",
            "StrategyRAGAgent",
            "RetentionAdvisorAgent",
            "EmailDraftingAgent",
            "SQLAgent",
            "KPIAgent",
            "DataVisualizationAgent",
        ],
        "tools": [
            "CustomerProfileTool",
            "ChurnPredictionTool",
            "ExplainabilityTool",
            "StrategyRAGTool",
            "RetentionTool",
            "EmailDraftingTool",
            "SQLTool",
            "KPITool",
            "VisualizationTool",
        ],
        "supervisor": "SupervisorAgent routes customer-id requests to RetentionCrewOrchestrator and keeps SQL/KPI/RAG/visual routes.",
        "crewai_process": "Sequential adapter with deterministic fallback; native CrewAI execution is detected but not required for fast CI.",
        "churn_model": "Persisted churn probabilities in churn_label.csv and PostgreSQL churn_prediction table.",
        "shap": "Global SHAP artifact reports/tables/shap_summary.csv; customer-local SHAP is not yet persisted.",
        "rag": "Local TF-IDF StrategyRetriever over data/docs/strategy_marketing.",
        "schemas": "AnalysisContext, ChurnPrediction, SHAPExplanation, RetrievedDocument, RetentionRecommendation.",
        "fastapi": "/health, /chat, /customers/{id}/profile, /rag/search, /sql/query.",
        "traces": "metadata.activity, agents_used, tools_used, execution_order, latency_ms, errors.",
        "tests": "Existing unit tests plus agentic evaluation tests.",
        "missing": [
            "Native CrewAI task telemetry",
            "Customer-level SHAP values aligned by observation/model version",
            "LLM token usage/cost capture",
            "Persistent evaluation history dashboard",
        ],
    }


def render_markdown(payload: dict[str, Any]) -> str:
    """Render a compact human-readable report."""
    lines = [
        "RETAINFLOW AGENT EVALUATION",
        "===========================",
        "",
        "Supervisor",
        "-----------",
        *_metric_lines(payload["routing"]["summary"]),
        "",
        "Tools",
        "-----",
        *_metric_lines(payload["tools"]["summary"]),
        "",
        "RAG",
        "---",
        *_metric_lines(payload["rag"]["summary"]),
        "",
        "Churn Model",
        "-----------",
        *_metric_lines(payload["churn_model"]),
        "",
        "Agent Response",
        "--------------",
        *_metric_lines(payload["agent_response"]),
        "",
        "Reliability",
        "-----------",
        *_metric_lines(payload["end_to_end"]["summary"]),
        f"End-to-end Routing Pass Rate     {_pass_rate(payload['end_to_end']['cases'])}",
        "",
        "Performance",
        "-----------",
        *_metric_lines(payload["performance"]),
        "",
        "Cost",
        "----",
        *_metric_lines(payload["cost"]),
        "",
        "Audit Missing Items",
        "-------------------",
        *[f"- {item}" for item in payload["audit"]["missing"]],
    ]
    return "\n".join(lines) + "\n"


def _report_dict(report) -> dict[str, Any]:
    return {"summary": report.summary, "cases": [asdict(case) for case in report.cases]}


def _metric_lines(metrics: dict[str, Any]) -> list[str]:
    return [f"{key.replace('_', ' ').title():32} {value}" for key, value in metrics.items()]


def _pass_rate(cases: list[dict[str, Any]]) -> str:
    if not cases:
        return "NOT_AVAILABLE"
    passed = sum(1 for case in cases if case.get("passed"))
    return f"{passed / len(cases):.2%}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run RetainFlow agentic evaluation.")
    parser.add_argument("--output-dir", default="evaluation/reports", help="Directory for JSON and Markdown reports.")
    args = parser.parse_args()
    payload = run(PROJECT_ROOT / args.output_dir)
    print(render_markdown(payload))


if __name__ == "__main__":
    main()
