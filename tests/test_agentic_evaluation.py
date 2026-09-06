from __future__ import annotations

from retainflow.evaluation.agentic.cases import AgentEvaluationCase, RAGEvaluationCase
from retainflow.evaluation.agentic.evaluators import RAGEvaluator, RoutingEvaluator, ToolEvaluator
from retainflow.rag import RetrievalResult


def test_routing_evaluator_scores_missing_and_unnecessary_agents() -> None:
    case = AgentEvaluationCase(
        test_id="R001",
        query="Pourquoi CUST_000001 ?",
        expected_intent="risk_explanation",
        expected_agents=["CustomerProfileAgent", "ChurnPredictionAgent", "ExplainabilityAgent"],
        forbidden_agents=["EmailDraftingAgent"],
    )
    trace = {
        "intent": "risk_explanation",
        "agents_used": ["CustomerProfileAgent", "ChurnPredictionAgent", "EmailDraftingAgent"],
    }

    result = RoutingEvaluator().evaluate_case(case, trace)

    assert result.passed is False
    assert result.metrics["agent_precision"] == 0.6667
    assert result.metrics["agent_recall"] == 0.6667
    assert result.details["missing_agents"] == ["ExplainabilityAgent"]
    assert result.details["unnecessary_agents"] == ["EmailDraftingAgent"]


def test_tool_evaluator_requires_expected_tools() -> None:
    case = AgentEvaluationCase(
        test_id="T001",
        query="Risque CUST_000001 ?",
        expected_tools=["CustomerProfileTool", "ChurnPredictionTool"],
        forbidden_tools=["EmailDraftingTool"],
    )
    trace = {
        "tools_used": ["CustomerProfileTool"],
        "activity": [{"tool": "CustomerProfileTool", "status": "completed"}],
    }

    result = ToolEvaluator().evaluate_case(case, trace)

    assert result.passed is False
    assert result.metrics["missing_tool_call_rate"] == 0.5
    assert result.details["missing_tools"] == ["ChurnPredictionTool"]


def test_rag_evaluator_computes_hit_rate_mrr_and_ndcg() -> None:
    class FakeRetriever:
        def corrective_search(self, query: str, top_k: int):
            class Result:
                results = [
                    RetrievalResult("irrelevant", "Other", query, 0.4, ""),
                    RetrievalResult("strategie_sensibilite_prix", "Price", query, 0.3, ""),
                ]

            return Result()

    case = RAGEvaluationCase(
        test_id="G001",
        query="prix",
        relevant_documents=["strategie_sensibilite_prix"],
    )

    result = RAGEvaluator(FakeRetriever(), top_k=5).evaluate_case(case)

    assert result.passed is True
    assert result.metrics["hit_rate_at_5"] == 1.0
    assert result.metrics["mrr"] == 0.5
    assert result.metrics["precision_at_5"] == 0.5
