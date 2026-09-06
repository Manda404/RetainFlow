"""CrewAI-ready orchestration for customer churn and retention analysis."""

from __future__ import annotations

import os
import re
from typing import Any, cast

import pandas as pd

from retainflow.agents.activity import activity_item, routing_activity
from retainflow.agents.base import AgentResponse
from retainflow.agents.churn_prediction_agent import ChurnPredictionAgent
from retainflow.agents.customer_profile_agent import CustomerProfileAgent
from retainflow.agents.email_drafting_agent import EmailDraftingAgent
from retainflow.agents.explainability_agent import ExplainabilityAgent
from retainflow.agents.llm_reasoning_agent import LLMReasoningAgent
from retainflow.agents.reasoning_orchestrator import ReasoningOrchestrator
from retainflow.agents.retention_advisor_agent import RetentionAdvisorAgent
from retainflow.agents.strategy_rag_agent import StrategyRAGAgent
from retainflow.config import PROJECT_ROOT, ChurnModelConfig
from retainflow.schemas import (
    AgentExecutionTrace,
    AnalysisContext,
    ChurnPrediction,
    IntentType,
    RetrievedDocument,
    RoutingDecision,
    SHAPExplanation,
    ToolExecutionTrace,
)


class RetentionCrewOrchestrator:
    """Select and execute only the agents needed for a customer request."""

    def __init__(
        self,
        config: ChurnModelConfig,
        *,
        customer_profile_agent: CustomerProfileAgent | None = None,
        churn_prediction_agent: ChurnPredictionAgent | None = None,
        explainability_agent: ExplainabilityAgent | None = None,
        rag_agent: StrategyRAGAgent | None = None,
        retention_agent: RetentionAdvisorAgent | None = None,
        email_agent: EmailDraftingAgent | None = None,
        reasoning_orchestrator: ReasoningOrchestrator | None = None,
        llm_reasoning_agent: LLMReasoningAgent | None = None,
    ) -> None:
        self.config = config
        self.customer_profile_agent = customer_profile_agent or CustomerProfileAgent(config)
        self.churn_prediction_agent = churn_prediction_agent or ChurnPredictionAgent(config)
        self.explainability_agent = explainability_agent or ExplainabilityAgent(config)
        self.rag_agent = rag_agent or StrategyRAGAgent()
        self.retention_agent = retention_agent or RetentionAdvisorAgent(config)
        self.email_agent = email_agent or EmailDraftingAgent()
        self.reasoning_orchestrator = reasoning_orchestrator or ReasoningOrchestrator(config.thresholds)
        self.llm_reasoning_agent = llm_reasoning_agent
        self.crewai_available = self._crewai_available()

    def answer(
        self,
        question: str,
        limit: int = 5,
        routing_decision: RoutingDecision | None = None,
    ) -> AgentResponse:
        """Run a typed multi-agent analysis for a customer-specific request."""
        customer_id = routing_decision.customer_id if routing_decision else self.extract_customer_id(question)
        intent = routing_decision.intent if routing_decision else self.intent(question)
        context = AnalysisContext(
            user_query=question,
            intent=intent,
            customer_id=customer_id,
            crewai_available=self.crewai_available,
            crewai_process="sequential" if self.crewai_available else None,
        )
        crew_blueprint = self._build_crewai_blueprint(
            routing_decision or self._default_decision(question, customer_id, intent)
        )
        activity = [
            routing_activity(
                "step_1",
                intent=intent.value,
                mode="crewai" if crew_blueprint["runtime"] == "crewai" else "deterministic_fallback",
                details=crew_blueprint,
            )
        ]

        if customer_id is None:
            context.errors.append("missing_customer_id")
            context.mark_completed()
            return self._response(
                context,
                "Please provide a customer identifier such as CUST_000123.",
                activity,
                data=None,
                business_type="text",
            )

        profile_response = self._run_profile(context, customer_id, activity)
        profile_frame = profile_response.data if isinstance(profile_response.data, pd.DataFrame) else pd.DataFrame()
        if profile_frame.empty:
            for agent, tool, label in [
                ("ExplainabilityAgent", "ExplainabilityTool", "Risk Explanation"),
                ("StrategyRAGAgent", "StrategyRAGTool", "Retention Knowledge"),
            ]:
                activity.append(
                    self._skipped(
                        f"step_{len(activity) + 1}",
                        agent,
                        tool,
                        label,
                        "Skipped because no customer profile was found.",
                    )
                )
            context.mark_completed()
            if context.errors:
                return self._response(
                    context,
                    (
                        f"Le profil client {customer_id} n'a pas pu etre recupere car la source "
                        "Customer360/PostgreSQL est temporairement indisponible. Aucune probabilite, "
                        "explication SHAP ou recommandation n'a ete inventee."
                    ),
                    activity,
                    data=None,
                    business_type="text",
                )
            return self._response(
                context,
                f"Customer not found: {customer_id}. Please verify the identifier or search for another customer.",
                activity,
                data=profile_frame,
                business_type="customer_not_found",
            )

        if intent == IntentType.CUSTOMER_PROFILE:
            context.mark_completed()
            answer = self._profile_answer(customer_id, profile_frame.iloc[0])
            return self._response(context, answer, activity, data=profile_frame, business_type="customer_profile")

        prediction_response = self._run_prediction(context, profile_frame, customer_id, activity)

        if intent in {
            IntentType.CHURN_EXPLANATION,
            IntentType.RETENTION_RECOMMENDATION,
            IntentType.EMAIL_DRAFT,
        }:
            self._run_shap(context, profile_frame, customer_id, activity)

        if intent in {IntentType.RETENTION_RECOMMENDATION, IntentType.EMAIL_DRAFT}:
            self._run_rag(context, question, limit, activity)
            self._run_retention(context, profile_frame, activity)

        email_data = None
        if intent == IntentType.EMAIL_DRAFT:
            email_data = self._run_email(context, profile_frame, activity)

        context.mark_completed()
        answer = self._final_answer(context, prediction_response.answer)
        llm_reasoning = self._run_llm_reasoning(context, question, answer, activity)
        if llm_reasoning:
            answer = llm_reasoning.answer
        data: Any = email_data if intent == IntentType.EMAIL_DRAFT and email_data is not None else profile_frame
        business_type = "email_draft" if intent == IntentType.EMAIL_DRAFT and context.generated_email else "risk_explanation"
        return self._response(context, answer, activity, data=data, business_type=business_type)

    @staticmethod
    def extract_customer_id(question: str) -> str | None:
        """Extract RetainFlow customer IDs from common user formats."""
        cust_match = re.search(r"\bCUST[_-]\d+\b", question, flags=re.IGNORECASE)
        if cust_match:
            return cust_match.group(0).replace("-", "_").upper()
        short_match = re.search(r"\bC-(\d+)\b", question, flags=re.IGNORECASE)
        if short_match:
            return f"CUST_{int(short_match.group(1)):06d}"
        return None

    @staticmethod
    def intent(question: str) -> IntentType:
        """Infer the minimum agent path required for a customer-specific question."""
        lowered = question.lower()
        wants_email = any(term in lowered for term in ("email", "mail", "message", "redige", "rédige", "draft"))
        wants_action = any(term in lowered for term in ("retenir", "retention", "rétention", "action", "recommande", "faire", "offre"))
        wants_why = any(term in lowered for term in ("pourquoi", "why", "explain", "explique", "facteur", "shap"))
        wants_risk = any(term in lowered for term in ("churn", "risque", "risk", "attrition"))
        if wants_email:
            return IntentType.EMAIL_DRAFT
        if wants_action:
            return IntentType.RETENTION_RECOMMENDATION
        if wants_why:
            return IntentType.CHURN_EXPLANATION
        if wants_risk:
            return IntentType.CHURN_PREDICTION
        return IntentType.CUSTOMER_PROFILE

    def _run_profile(self, context: AnalysisContext, customer_id: str, activity: list[dict[str, Any]]) -> AgentResponse:
        context.agents_used.append("CustomerProfileAgent")
        context.tools_used.append("CustomerProfileTool")
        context.execution_order.append("CustomerProfileAgent")
        try:
            response = self.customer_profile_agent.by_customer_id(customer_id)
            if isinstance(response.data, pd.DataFrame) and not response.data.empty:
                context.customer_profile = response.data.iloc[0].to_dict()
            activity.append(
                activity_item(
                    id=f"step_{len(activity) + 1}",
                    agent="CustomerProfileAgent",
                    tool="CustomerProfileTool",
                    business_label="Customer Data",
                    status="completed" if context.customer_profile else "skipped",
                    summary=response.answer,
                    details={"rows": response.metadata.get("row_count", 0), "sql": response.metadata.get("sql")},
                )
            )
            return response
        except Exception:
            context.errors.append("CustomerProfileAgent: customer_profile_unavailable")
            activity.append(
                self._failed(
                    "CustomerProfileAgent",
                    "CustomerProfileTool",
                    "Customer Data",
                    "Customer profile source is unavailable.",
                )
            )
            return AgentResponse(
                "CustomerProfileAgent",
                "Customer profile source is unavailable.",
                pd.DataFrame(),
                {},
                "customer_not_found",
            )

    def _run_prediction(self, context: AnalysisContext, profile: pd.DataFrame, customer_id: str, activity: list[dict[str, Any]]) -> AgentResponse:
        context.agents_used.append("ChurnPredictionAgent")
        context.tools_used.append("ChurnPredictionTool")
        context.execution_order.append("ChurnPredictionAgent")
        try:
            response = self.churn_prediction_agent.from_profile(profile, customer_id)
            if isinstance(response.data, dict):
                context.churn_prediction = ChurnPrediction(**response.data)
            else:
                context.warnings.append("Churn prediction did not return structured data.")
            activity.append(response.metadata["activity"][0] | {"id": f"step_{len(activity) + 1}"})
            return response
        except Exception:
            context.errors.append("ChurnPredictionAgent: prediction_unavailable")
            activity.append(
                self._failed(
                    "ChurnPredictionAgent",
                    "ChurnPredictionTool",
                    "Churn Prediction",
                    "Churn prediction is unavailable.",
                )
            )
            return AgentResponse("ChurnPredictionAgent", "La prediction de churn est temporairement indisponible.", business_type="risk_explanation")

    def _run_llm_reasoning(
        self,
        context: AnalysisContext,
        question: str,
        deterministic_answer: str,
        activity: list[dict[str, Any]],
    ):
        if (
            self.llm_reasoning_agent is None
            or not getattr(self.llm_reasoning_agent, "enabled", False)
            or context.intent not in {IntentType.CHURN_PREDICTION, IntentType.CHURN_EXPLANATION}
        ):
            return None
        if context.customer_id is None:
            return None
        context.agents_used.append("LLMReasoningAgent")
        context.execution_order.append("LLMReasoningAgent")
        try:
            result = self.llm_reasoning_agent.explain_customer_risk(
                question=question,
                customer_id=context.customer_id,
                deterministic_answer=deterministic_answer,
                reasoning={
                    "prediction": context.churn_prediction.model_dump(mode="json") if context.churn_prediction else None,
                    "shap_drivers": context.shap_explanation.top_positive_contributors if context.shap_explanation else [],
                    "retention_recommendation": context.retention_recommendation.model_dump(mode="json") if context.retention_recommendation else None,
                },
            )
            context.llm_reasoning = {
                "enabled": getattr(self.llm_reasoning_agent, "enabled", False),
                "used": result is not None,
                "provider": getattr(self.llm_reasoning_agent, "provider", None),
                "model": getattr(self.llm_reasoning_agent, "model", None),
                "confidence": result.confidence if result else None,
                "used_facts": result.used_facts if result else [],
            }
            activity.append(
                activity_item(
                    id=f"step_{len(activity) + 1}",
                    agent="LLMReasoningAgent",
                    business_label="Final Explanation Drafting",
                    status="completed" if result else "skipped",
                    summary=(
                        "LLM wrote the final customer explanation from verified evidence."
                        if result
                        else "LLM unavailable; deterministic explanation was used."
                    ),
                    details=context.llm_reasoning,
                )
            )
            return result
        except Exception:
            context.errors.append("LLMReasoningAgent: llm_reasoning_unavailable")
            context.llm_reasoning = {
                "enabled": getattr(self.llm_reasoning_agent, "enabled", False),
                "used": False,
                "provider": getattr(self.llm_reasoning_agent, "provider", None),
                "model": getattr(self.llm_reasoning_agent, "model", None),
                "error": "LLM reasoning is unavailable.",
            }
            activity.append(
                self._failed(
                    "LLMReasoningAgent",
                    "LLM",
                    "Final Explanation Drafting",
                    "LLM reasoning is unavailable.",
                )
            )
            return None

    def _run_shap(self, context: AnalysisContext, profile: pd.DataFrame, customer_id: str, activity: list[dict[str, Any]]) -> None:
        context.agents_used.append("ExplainabilityAgent")
        context.tools_used.append("ExplainabilityTool")
        context.execution_order.append("ExplainabilityAgent")
        try:
            response = self.explainability_agent.global_drivers(top_n=5)
            shap_frame = response.data if isinstance(response.data, pd.DataFrame) else pd.DataFrame()
            reasoning = self.reasoning_orchestrator.explain_customer_risk(
                customer_id=customer_id,
                profile=profile,
                shap_summary=shap_frame,
            )
            context.agents_used.append("ReasoningOrchestrator")
            context.execution_order.append("ReasoningOrchestrator")
            unavailable_reason = None
            if shap_frame.empty:
                unavailable_reason = (
                    "Local SHAP is unavailable; no global importance is presented as customer evidence."
                )
                context.warnings.append(unavailable_reason)
            elif context.churn_prediction:
                context.warnings.append(
                    "Only global SHAP context is available; it is not a local explanation for this customer."
                )
            context.shap_explanation = SHAPExplanation(
                scope="unavailable" if shap_frame.empty else "global",
                customer_id=customer_id,
                model_version=context.churn_prediction.model_version if context.churn_prediction else None,
                prediction_probability=(
                    context.churn_prediction.churn_probability if context.churn_prediction else None
                ),
                top_positive_contributors=[] if shap_frame.empty else reasoning.metadata.get("shap_drivers", []),
                protective_factors=[],
                unavailable_reason=unavailable_reason,
            )
            activity.append(
                activity_item(
                    id=f"step_{len(activity) + 1}",
                    agent="ExplainabilityAgent",
                    tool="ExplainabilityTool",
                    business_label="Risk Explanation",
                    status="completed" if not shap_frame.empty else "skipped",
                    summary=(
                        "Loaded global SHAP drivers for model context only; local SHAP is not available."
                        if not shap_frame.empty
                        else "Local SHAP explanation is unavailable."
                    ),
                    details={
                        "scope": context.shap_explanation.scope,
                        "drivers": len(context.shap_explanation.top_positive_contributors),
                    },
                    sources=[{"type": "artifact", "path": response.metadata.get("artifact")}],
                )
            )
        except Exception:
            context.errors.append("ExplainabilityAgent: shap_unavailable")
            context.shap_explanation = SHAPExplanation(unavailable_reason="Local SHAP is unavailable.")
            activity.append(
                self._failed(
                    "ExplainabilityAgent",
                    "ExplainabilityTool",
                    "Risk Explanation",
                    "Local SHAP is unavailable.",
                )
            )

    def _run_rag(self, context: AnalysisContext, question: str, limit: int, activity: list[dict[str, Any]]) -> None:
        context.agents_used.append("StrategyRAGAgent")
        context.tools_used.append("StrategyRAGTool")
        context.execution_order.append("StrategyRAGAgent")
        try:
            customer_profile = context.customer_profile if isinstance(context.customer_profile, dict) else None
            response = self.rag_agent.search(self._rag_query(question, customer_profile), limit=min(limit, 5))
            docs = response.data if isinstance(response.data, pd.DataFrame) else pd.DataFrame()
            context.retrieved_documents = [
                RetrievedDocument(
                    **{
                        key: row.get(key)
                        for key in ["document_id", "title", "path", "source", "score", "content", "preview"]
                        if key in row
                    }
                )
                for row in docs.to_dict(orient="records")
            ]
            sources = [doc.model_dump(mode="json", exclude_none=True) for doc in context.retrieved_documents]
            activity.append(
                activity_item(
                    id=f"step_{len(activity) + 1}",
                    agent="StrategyRAGAgent",
                    tool="StrategyRAGTool",
                    business_label="Retention Knowledge",
                    status="completed" if sources else "skipped",
                    summary=response.answer,
                    details={"documents": len(sources), "retrieval_status": response.metadata.get("retrieval_status")},
                    sources=sources or None,
                )
            )
        except Exception:
            context.errors.append("StrategyRAGAgent: retrieval_unavailable")
            activity.append(
                self._failed(
                    "StrategyRAGAgent",
                    "StrategyRAGTool",
                    "Retention Knowledge",
                    "Retention knowledge retrieval is unavailable.",
                )
            )

    @staticmethod
    def _rag_query(question: str, customer_profile: dict[str, Any] | None) -> str:
        """Enrich retrieval with verified Customer360 signals."""
        if not customer_profile:
            return question
        terms = [question]
        if RetentionCrewOrchestrator._numeric(customer_profile.get("price_sensitivity_score")) >= 0.65:
            terms.append("sensibilite prix hausse prime remise fidelite ajustement garanties")
        if RetentionCrewOrchestrator._numeric(customer_profile.get("payment_incidents_6m")) > 0:
            terms.append("incidents paiement rejet prelevement mensualisation regularisation budget")
        if RetentionCrewOrchestrator._numeric(customer_profile.get("complaints_6m")) > 0:
            terms.append("reclamation insatisfaction service dossier non resolu geste commercial")
        satisfaction = RetentionCrewOrchestrator._numeric(customer_profile.get("avg_satisfaction_score_12m"))
        if satisfaction and satisfaction < 3.5:
            terms.append("satisfaction faible insatisfaction service appel conseiller")
        renewal_days = RetentionCrewOrchestrator._numeric(customer_profile.get("renewal_days_min"))
        if renewal_days and renewal_days <= 45:
            terms.append("renouvellement proche echeance contrat appel proactif retention")
        return " ".join(terms)

    def _run_retention(self, context: AnalysisContext, profile: pd.DataFrame, activity: list[dict[str, Any]]) -> None:
        context.agents_used.append("RetentionAdvisorAgent")
        context.execution_order.append("RetentionAdvisorAgent")
        recommendation = self.retention_agent.recommend_from_context(
            profile=profile,
            prediction=context.churn_prediction,
            documents=context.retrieved_documents,
        )
        context.retention_recommendation = recommendation
        activity.append(
            activity_item(
                id=f"step_{len(activity) + 1}",
                agent="RetentionAdvisorAgent",
                business_label="Retention Recommendation",
                status="completed",
                summary=f"Prepared a {recommendation.priority} retention action from verified policy context.",
                details=recommendation.model_dump(mode="json"),
            )
        )

    def _run_email(self, context: AnalysisContext, profile: pd.DataFrame, activity: list[dict[str, Any]]) -> Any:
        context.agents_used.append("EmailDraftingAgent")
        context.tools_used.append("EmailDraftingTool")
        context.execution_order.append("EmailDraftingAgent")
        try:
            draft_response = self.email_agent.draft_first(profile)
            context.generated_email = draft_response.data.__dict__ if draft_response.data is not None else None
            activity.append(draft_response.metadata["activity"][0] | {"id": f"step_{len(activity) + 1}"})
            return draft_response.data
        except Exception:
            context.errors.append("EmailDraftingAgent: email_draft_unavailable")
            activity.append(
                self._failed(
                    "EmailDraftingAgent",
                    "EmailDraftingTool",
                    "Email Generation",
                    "Email draft is unavailable because the recommendation is incomplete.",
                )
            )
            return None

    def _final_answer(self, context: AnalysisContext, prediction_answer: str) -> str:
        parts = [prediction_answer]
        if context.shap_explanation:
            if context.shap_explanation.unavailable_reason:
                parts.append("L'explication detaillee SHAP est temporairement indisponible.")
            elif context.shap_explanation.top_positive_contributors:
                labels = [
                    str(item.get("label") or item.get("feature"))
                    for item in context.shap_explanation.top_positive_contributors[:3]
                ]
                parts.append(
                    "Contexte SHAP global du modele, non specifique a ce client: "
                    + ", ".join(labels)
                    + ". L'explication locale client n'est pas disponible."
                )
        if context.retention_recommendation:
            rec = context.retention_recommendation
            if rec.knowledge_base_recommendations:
                parts.append("Les documents de la Knowledge Base soutiennent l'action suivante: " + rec.knowledge_base_recommendations[0])
            parts.append(f"Action recommandee: {rec.recommended_action}")
        if context.errors:
            parts.append("Certaines capacites ont echoue sans valeur inventee: " + "; ".join(context.errors))
        return "\n\n".join(part for part in parts if part)

    def _response(
        self,
        context: AnalysisContext,
        answer: str,
        activity: list[dict[str, Any]],
        *,
        data: Any,
        business_type: str,
    ) -> AgentResponse:
        context.agent_traces = self._agent_traces(activity)
        metadata = context.model_dump(mode="json")
        metadata["activity"] = activity
        metadata["steps"] = context.agents_used
        metadata["agents_used"] = context.agents_used
        metadata["tools_used"] = context.tools_used
        if context.churn_prediction:
            metadata["churn_probability"] = context.churn_prediction.churn_probability
            metadata["risk_level"] = context.churn_prediction.risk_level
            metadata["model_version"] = context.churn_prediction.model_version
        if context.shap_explanation:
            metadata["top_drivers"] = context.shap_explanation.top_positive_contributors
        if context.retention_recommendation:
            metadata["recommended_action"] = context.retention_recommendation.model_dump(mode="json")
        if context.retrieved_documents:
            metadata["sources"] = [
                document.model_dump(mode="json", exclude_none=True)
                for document in context.retrieved_documents
            ]
        return AgentResponse(
            agent_name="SupervisorAgent",
            answer=answer,
            data=data,
            metadata=metadata,
            business_type=business_type,
        )

    @staticmethod
    def _agent_traces(activity: list[dict[str, Any]]) -> list[AgentExecutionTrace]:
        traces: list[AgentExecutionTrace] = []
        for item in activity:
            agent = item.get("agent")
            status = item.get("status")
            if not isinstance(agent, str) or status not in {"completed", "failed", "skipped"}:
                continue
            tool = item.get("tool")
            tool_traces = []
            if isinstance(tool, str):
                tool_traces.append(
                    ToolExecutionTrace(
                        tool=tool,
                        status=status,
                        error=item.get("error") if isinstance(item.get("error"), str) else None,
                    )
                )
            traces.append(
                AgentExecutionTrace(
                    agent=agent,
                    status=status,
                    tools=tool_traces,
                    error=item.get("error") if isinstance(item.get("error"), str) else None,
                )
            )
        return traces

    @staticmethod
    def _profile_answer(customer_id: str, row: pd.Series) -> str:
        segment = row.get("customer_segment") or "segment inconnu"
        region = row.get("region") or "region inconnue"
        return f"Profil charge pour {customer_id}: {segment}, {region}. Les donnees absentes ne sont pas inferees."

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
            value = row.get(key)
            if value is not None and not pd.isna(value) and str(value).strip():
                return str(value)
        return None

    @staticmethod
    def _numeric(value: Any) -> float:
        try:
            if value is None or pd.isna(value):
                return 0.0
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _skipped(step_id: str, agent: str, tool: str, label: str, summary: str) -> dict[str, Any]:
        return activity_item(
            id=step_id,
            agent=agent,
            tool=tool,
            business_label=label,
            status="skipped",
            summary=summary,
        )

    @staticmethod
    def _failed(agent: str, tool: str, label: str, error: str) -> dict[str, Any]:
        return activity_item(
            id="step_failed",
            agent=agent,
            tool=tool,
            business_label=label,
            status="failed",
            summary=f"{label} failed.",
            error=error,
        )

    @staticmethod
    def _crewai_available() -> bool:
        RetentionCrewOrchestrator._prepare_crewai_runtime()
        try:
            import crewai  # noqa: F401
        except Exception:
            return False
        return True

    @staticmethod
    def _prepare_crewai_runtime() -> None:
        """Keep CrewAI local storage inside the project when the host home is restricted."""
        crewai_home = os.getenv("RETAINFLOW_CREWAI_HOME")
        if not crewai_home:
            crewai_home = str(PROJECT_ROOT / ".retainflow_runtime")
            os.environ["RETAINFLOW_CREWAI_HOME"] = crewai_home
        os.environ["HOME"] = crewai_home
        os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
        os.environ.setdefault("OTEL_SDK_DISABLED", "true")

    @staticmethod
    def _default_decision(
        question: str,
        customer_id: str | None,
        intent: IntentType,
    ) -> RoutingDecision:
        return RoutingDecision(
            intent=intent,
            customer_id=customer_id,
            required_agents=[],
            required_tools=[],
            confidence=1.0,
            reason=f"Fallback decision for: {question[:120]}",
        )

    @staticmethod
    def _build_crewai_blueprint(decision: RoutingDecision) -> dict[str, Any]:
        """Build CrewAI objects when available and expose the runtime plan."""
        blueprint: dict[str, Any] = {
            "requested_runtime": "crewai",
            "runtime": "deterministic_fallback",
            "process": "sequential",
            "agents": decision.required_agents,
            "tasks": [f"{agent}:{decision.intent.value}" for agent in decision.required_agents],
            "tools": decision.required_tools,
            "execution_boundary": (
                "CrewAI runs the control-plane tasks; RetainFlow deterministic tools execute the "
                "data, ML, SHAP, RAG, and policy operations."
            ),
        }
        try:
            RetentionCrewOrchestrator._prepare_crewai_runtime()
            from crewai import Agent, Crew, Process, Task
            from crewai.llms.base_llm import BaseLLM
        except Exception as exc:
            blueprint["unavailable_reason"] = str(exc)
            return blueprint

        class RetainFlowNoopLLM(BaseLLM):
            def call(
                self,
                messages: str | list[Any],
                tools: list[dict[str, Any]] | None = None,
                callbacks: list[Any] | None = None,
                available_functions: dict[str, Any] | None = None,
                from_task: Any | None = None,
                from_agent: Any | None = None,
                response_model: type[Any] | None = None,
            ) -> str:
                return "RetainFlow deterministic tool execution is handled outside the LLM."

        noop_llm = RetainFlowNoopLLM(model="retainflow-deterministic-noop", provider="retainflow")
        agents = [
            Agent(
                role=agent_name,
                goal=f"Execute the {decision.intent.value} step using RetainFlow deterministic tools.",
                backstory="RetainFlow production agent. Use tool outputs only; never invent facts.",
                llm=noop_llm,
                verbose=False,
                allow_delegation=False,
            )
            for agent_name in decision.required_agents
        ]
        tasks = [
            Task(
                description=f"Run {agent.role} for request intent {decision.intent.value}.",
                expected_output="Structured RetainFlow context update.",
                agent=agent,
            )
            for agent in agents
        ]
        crew = Crew(agents=cast(Any, agents), tasks=tasks, process=Process.sequential, verbose=False)
        kickoff = crew.kickoff(inputs={"intent": decision.intent.value, "customer_id": decision.customer_id or ""})
        blueprint["runtime"] = "crewai"
        blueprint["kickoff_status"] = "completed"
        blueprint["kickoff_output_type"] = type(kickoff).__name__
        blueprint["crewai_agents"] = [agent.role for agent in agents]
        blueprint["crewai_tasks"] = [task.description for task in tasks]
        return blueprint
