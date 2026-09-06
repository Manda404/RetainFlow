"""Supervisor agent that routes business questions to RetainFlow workflows."""

from __future__ import annotations

import re
from typing import Any

from retainflow.agents.activity import activity_item, routing_activity
from retainflow.agents.base import AgentResponse
from retainflow.agents.customer_profile_agent import CustomerProfileAgent
from retainflow.agents.data_visualization_agent import DataVisualizationAgent
from retainflow.agents.email_drafting_agent import EmailDraftingAgent
from retainflow.agents.explainability_agent import ExplainabilityAgent
from retainflow.agents.kpi_agent import KPIAgent
from retainflow.agents.llm_reasoning_agent import LLMReasoningAgent
from retainflow.agents.llm_router import LLMRouter
from retainflow.agents.reasoning_orchestrator import ReasoningOrchestrator
from retainflow.agents.retention_advisor_agent import RetentionAdvisorAgent
from retainflow.agents.sql_agent import SQLAgent
from retainflow.agents.strategy_rag_agent import StrategyRAGAgent
from retainflow.config import ChurnModelConfig
from retainflow.crews import RetentionCrewOrchestrator
from retainflow.schemas import IntentType, RoutingDecision


class SupervisorAgent:
    """Coordinate RetainFlow workflows with a typed routing decision."""

    _customer_workflow_intents = {
        IntentType.CUSTOMER_PROFILE,
        IntentType.CHURN_PREDICTION,
        IntentType.CHURN_EXPLANATION,
        IntentType.RETENTION_RECOMMENDATION,
        IntentType.EMAIL_DRAFT,
    }

    def __init__(
        self,
        config: ChurnModelConfig,
        sql_agent: SQLAgent | None = None,
        kpi_agent: KPIAgent | None = None,
        retention_agent: RetentionAdvisorAgent | None = None,
        explainability_agent: ExplainabilityAgent | None = None,
        visualization_agent: DataVisualizationAgent | None = None,
        email_agent: EmailDraftingAgent | None = None,
        rag_agent: StrategyRAGAgent | None = None,
        customer_profile_agent: CustomerProfileAgent | None = None,
        llm_router: LLMRouter | None = None,
        reasoning_orchestrator: ReasoningOrchestrator | None = None,
        llm_reasoning_agent: LLMReasoningAgent | None = None,
        retention_crew: RetentionCrewOrchestrator | None = None,
    ) -> None:
        self.config = config
        self.sql_agent = sql_agent or SQLAgent(config)
        self.kpi_agent = kpi_agent or KPIAgent(config)
        self.retention_agent = retention_agent or RetentionAdvisorAgent(config)
        self.explainability_agent = explainability_agent or ExplainabilityAgent(config)
        self.visualization_agent = visualization_agent or DataVisualizationAgent()
        self.email_agent = email_agent or EmailDraftingAgent()
        self.rag_agent = rag_agent or StrategyRAGAgent()
        self.customer_profile_agent = customer_profile_agent or CustomerProfileAgent(config)
        self.llm_router = llm_router or LLMRouter.from_env()
        self.reasoning_orchestrator = reasoning_orchestrator or ReasoningOrchestrator(config.thresholds)
        self.llm_reasoning_agent = llm_reasoning_agent or LLMReasoningAgent.from_env()
        self.retention_crew = retention_crew or RetentionCrewOrchestrator(
            config,
            customer_profile_agent=self.customer_profile_agent,
            explainability_agent=self.explainability_agent,
            rag_agent=self.rag_agent,
            retention_agent=self.retention_agent,
            email_agent=self.email_agent,
            reasoning_orchestrator=self.reasoning_orchestrator,
            llm_reasoning_agent=self.llm_reasoning_agent,
        )

    def answer(self, question: str, limit: int = 5) -> AgentResponse:
        """Route a question to the safest supported workflow."""
        decision = self.route(question)
        routing = decision.model_dump(mode="json")
        activity = [
            routing_activity("step_1", intent=decision.intent.value, mode=decision.mode)
        ]

        if (
            decision.intent == IntentType.RETENTION_RECOMMENDATION
            and decision.customer_id is None
            and self._asks_for_retention_ranking(question.lower())
        ):
            try:
                priority = self.retention_agent.top_clients(limit=limit)
            except Exception:
                activity.append(
                    activity_item(
                        id="step_2",
                        agent="RetentionAdvisorAgent",
                        tool="RetentionTool",
                        business_label="Priority Customers",
                        status="failed",
                        summary="Priority customer retrieval failed.",
                        error="Retention priority source is unavailable.",
                    )
                )
                return AgentResponse(
                    agent_name="SupervisorAgent",
                    answer=(
                        "La liste des clients a risque n'a pas pu etre recuperee car la source "
                        "PostgreSQL est temporairement indisponible. Aucun client fictif n'a ete retourne."
                    ),
                    metadata={
                        "steps": ["RetentionAdvisorAgent"],
                        "routing": routing,
                        "activity": activity,
                        "errors": ["RetentionAdvisorAgent: priority_source_unavailable"],
                    },
                    business_type="text",
                )
            activity.append(
                activity_item(
                    id="step_2",
                    agent="RetentionAdvisorAgent",
                    tool="RetentionTool",
                    business_label="Priority Customers",
                    status="completed",
                    summary=f"Retrieved {priority.metadata.get('row_count', 0)} priority customers.",
                    details={
                        "rows": priority.metadata.get("row_count", 0),
                        "sql": priority.metadata.get("sql"),
                    },
                )
            )
            return AgentResponse(
                agent_name="SupervisorAgent",
                answer=priority.answer,
                data=priority.data,
                metadata={
                    "steps": ["RetentionAdvisorAgent"],
                    "routing": routing,
                    "priority_sql": priority.metadata.get("sql"),
                    "activity": activity,
                },
                business_type="customer_ranking",
            )

        if decision.intent in self._customer_workflow_intents:
            if decision.customer_id is None:
                return self._text_response(
                    "Please provide a customer identifier such as CUST_000123.",
                    decision,
                    activity,
                )
            response = self.retention_crew.answer(question, limit=limit, routing_decision=decision)
            response.metadata.setdefault("routing", routing)
            return response

        if decision.intent == IntentType.SQL_ANALYSIS:
            return self._sql_response(question, limit, decision, activity)

        if decision.intent == IntentType.VISUALIZATION:
            return self._visualization_response(question, limit, decision, activity)

        if decision.intent == IntentType.KPI_ANALYSIS:
            response = self.kpi_agent.answer(question)
            response.metadata["routing"] = routing
            response.metadata["activity"] = activity + [
                activity_item(
                    id="step_2",
                    agent="KPIAgent",
                    tool="KPITool",
                    business_label="Business KPI",
                    status="completed",
                    summary=f"Computed KPI: {response.metadata.get('kpi', 'business metric')}.",
                    details={
                        "rows": response.metadata.get("row_count", 0),
                        "kpi": response.metadata.get("kpi"),
                        "sql": response.metadata.get("sql"),
                    },
                )
            ]
            return AgentResponse(
                agent_name=response.agent_name,
                answer=response.answer,
                data=response.data,
                metadata=response.metadata,
                business_type="kpi",
            )

        if decision.intent == IntentType.GENERAL_KNOWLEDGE:
            if self._asks_for_churn_definition(question.lower()):
                return self._text_response(
                    (
                        "Le churn designe le depart ou la perte d'un client. Dans RetainFlow, "
                        "il correspond au risque qu'un client resilie ou ne renouvelle pas ses contrats; "
                        "ce risque sert ensuite a prioriser les actions de retention."
                    ),
                    decision,
                    activity,
                )
            strategy = self.rag_agent.search(question, limit=3)
            strategy_activity = strategy.metadata.get("activity", [])
            rag_sources = strategy_activity[0].get("sources") if strategy_activity else None
            activity.append(
                activity_item(
                    id="step_2",
                    agent="StrategyRAGAgent",
                    tool="StrategyRAGTool",
                    business_label="Retention Knowledge",
                    status="completed",
                    summary=f"Retrieved {strategy.metadata.get('top_k', 0)} strategy candidates.",
                    details={
                        "top_k": strategy.metadata.get("top_k"),
                        "retrieval_status": strategy.metadata.get("retrieval_status"),
                        "corrected": strategy.metadata.get("corrected"),
                    },
                    sources=rag_sources,
                )
            )
            return AgentResponse(
                agent_name="SupervisorAgent",
                answer=strategy.answer,
                data=strategy.data,
                metadata={"steps": ["StrategyRAGAgent"], "routing": routing, "activity": activity},
                business_type="retention_strategy",
            )

        if self._is_greeting(question.lower()):
            return self._text_response(
                "Bonjour. Je peux aider sur les clients a risque, un profil CUST_..., une explication churn, une strategie de retention, un KPI ou une visualisation.",
                decision,
                activity,
            )

        return self._text_response(
            "Je ne peux pas traiter cette demande avec les capacites RetainFlow disponibles. "
            "Je peux repondre sur les clients a risque, un profil client CUST_..., les strategies "
            "de retention, les KPI, les visualisations, les emails de retention ou certains comptages en base.",
            decision,
            activity
            + [
                activity_item(
                    id="step_2",
                    agent="SupervisorAgent",
                    business_label="Capability Check",
                    status="skipped",
                    summary="No safe RetainFlow workflow matched the request.",
                )
            ],
        )

    def route(self, question: str) -> RoutingDecision:
        """Return a typed route, using deterministic rules before optional LLM."""
        customer_id = self._extract_customer_id(question)
        deterministic = self._deterministic_decision(question, customer_id)
        if deterministic.confidence >= 0.85:
            return deterministic

        route = self.llm_router.route(question)
        if route is None:
            return deterministic

        llm_intent = self._legacy_to_intent(route.intent)
        if deterministic.intent in {
            IntentType.SQL_ANALYSIS,
            IntentType.VISUALIZATION,
            IntentType.KPI_ANALYSIS,
            IntentType.GENERAL_KNOWLEDGE,
        }:
            deterministic.mode = "deterministic_override"
            deterministic.reason = (
                f"Business wording explicitly maps to a protected workflow; llm_intent={route.intent}."
            )
            return deterministic
        return self._decision_for(
            llm_intent,
            question,
            customer_id,
            confidence=route.confidence,
            mode="llm",
            reason=route.reason,
        )

    def _sql_response(
        self,
        question: str,
        limit: int,
        decision: RoutingDecision,
        activity: list[dict[str, Any]],
    ) -> AgentResponse:
        try:
            sql_response = self.sql_agent.answer(question, limit=limit)
        except Exception:
            activity.append(
                activity_item(
                    id="step_2",
                    agent="SQLAgent",
                    tool="SQLTool",
                    business_label="Database Query",
                    status="failed",
                    summary="Database query failed.",
                    error="Database query source is unavailable or rejected.",
                )
            )
            return AgentResponse(
                agent_name="SupervisorAgent",
                answer=(
                    "La requete data n'a pas pu etre executee avec les garde-fous RetainFlow. "
                    "Aucune donnee fictive n'a ete retournee."
                ),
                metadata={
                    "steps": ["SQLAgent"],
                    "routing": decision.model_dump(mode="json"),
                    "activity": activity,
                    "errors": ["SQLAgent: query_unavailable"],
                },
                business_type="text",
            )
        activity.append(
            activity_item(
                id="step_2",
                agent="SQLAgent",
                tool="SQLTool",
                business_label="Database Query",
                status="completed",
                summary=sql_response.answer,
                details={
                    "rows": sql_response.metadata.get("row_count", 0),
                    "sql": sql_response.metadata.get("sql"),
                },
            )
        )
        return AgentResponse(
            agent_name="SupervisorAgent",
            answer=sql_response.answer,
            data=sql_response.data,
            metadata={
                "steps": ["SQLAgent"],
                "routing": decision.model_dump(mode="json"),
                "sql": sql_response.metadata.get("sql"),
                "activity": activity,
            },
            business_type=sql_response.business_type,
        )

    def _visualization_response(
        self,
        question: str,
        limit: int,
        decision: RoutingDecision,
        activity: list[dict[str, Any]],
    ) -> AgentResponse:
        try:
            sql_response = self.sql_agent.answer(question, limit=max(limit, 20))
            visual_response = self.visualization_agent.answer(question, sql_response.data)
        except Exception:
            activity.append(
                activity_item(
                    id="step_2",
                    agent="SQLAgent",
                    tool="SQLTool",
                    business_label="Customer Data",
                    status="failed",
                    summary="Visualization data query failed.",
                    error="Visualization source data is unavailable.",
                )
            )
            return AgentResponse(
                agent_name="SupervisorAgent",
                answer=(
                    "La visualisation n'a pas pu etre produite car les donnees source sont "
                    "temporairement indisponibles."
                ),
                metadata={
                    "steps": ["SQLAgent"],
                    "routing": decision.model_dump(mode="json"),
                    "activity": activity,
                    "errors": ["DataVisualizationAgent: source_data_unavailable"],
                },
                business_type="text",
            )
        activity.extend(
            [
                activity_item(
                    id="step_2",
                    agent="SQLAgent",
                    tool="SQLTool",
                    business_label="Customer Data",
                    status="completed",
                    summary=f"Retrieved {sql_response.metadata.get('row_count', 0)} rows for visualization.",
                    details={
                        "rows": sql_response.metadata.get("row_count", 0),
                        "sql": sql_response.metadata.get("sql"),
                    },
                ),
                activity_item(
                    id="step_3",
                    agent="DataVisualizationAgent",
                    tool="VisualizationTool",
                    business_label="Business Visualization",
                    status="completed",
                    summary="Generated a business chart from query results.",
                    details={
                        "chart_type": visual_response.metadata.get("chart_type"),
                        "title": visual_response.metadata.get("title"),
                    },
                ),
            ]
        )
        return AgentResponse(
            agent_name="SupervisorAgent",
            answer=f"I executed a read-only SQL query and generated a visual. {visual_response.answer}",
            data=visual_response.data,
            metadata={
                "steps": ["SQLAgent", "DataVisualizationAgent"],
                "routing": decision.model_dump(mode="json"),
                "sql": sql_response.metadata.get("sql"),
                "visualization": visual_response.metadata,
                "activity": activity,
            },
            business_type="visualization",
        )

    @staticmethod
    def _text_response(
        answer: str,
        decision: RoutingDecision,
        activity: list[dict[str, Any]],
    ) -> AgentResponse:
        return AgentResponse(
            agent_name="SupervisorAgent",
            answer=answer,
            metadata={
                "steps": ["SupervisorAgent"],
                "routing": decision.model_dump(mode="json"),
                "activity": activity,
            },
            business_type="text",
        )

    def _deterministic_decision(
        self,
        question: str,
        customer_id: str | None,
    ) -> RoutingDecision:
        lowered = question.lower()
        if customer_id:
            wants_email = any(term in lowered for term in ("email", "mail", "message", "redige", "rédige", "draft"))
            wants_action = any(term in lowered for term in ("retenir", "retention", "rétention", "action", "recommande", "faire", "offre"))
            wants_why = any(term in lowered for term in ("pourquoi", "why", "explain", "explique", "facteur", "shap"))
            wants_risk = any(term in lowered for term in ("churn", "risque", "risk", "attrition"))
            if wants_email:
                return self._decision_for(IntentType.EMAIL_DRAFT, question, customer_id)
            if wants_action:
                return self._decision_for(IntentType.RETENTION_RECOMMENDATION, question, customer_id)
            if wants_why:
                return self._decision_for(IntentType.CHURN_EXPLANATION, question, customer_id)
            if wants_risk:
                return self._decision_for(IntentType.CHURN_PREDICTION, question, customer_id)
            return self._decision_for(IntentType.CUSTOMER_PROFILE, question, customer_id)
        if any(word in lowered for word in ("chart", "graph", "plot", "visual", "visualize", "visualise", "visuel")):
            return self._decision_for(IntentType.VISUALIZATION, question, customer_id)
        if self._asks_for_data_count(lowered) or self._asks_for_data_query(lowered):
            return self._decision_for(IntentType.SQL_ANALYSIS, question, customer_id)
        if any(word in lowered for word in ("kpi", "metric", "metrics", "rate", "taux", "volume", "distribution", "repartition")):
            return self._decision_for(IntentType.KPI_ANALYSIS, question, customer_id)
        if any(word in lowered for word in ("strategie", "stratégie", "marketing", "campagne", "cible", "offre", "strategy", "campaign", "target", "offer", "prix", "tarif", "remise", "levier", "leviers")):
            return self._decision_for(IntentType.GENERAL_KNOWLEDGE, question, customer_id)
        if self._asks_for_retention_ranking(lowered):
            return self._decision_for(IntentType.RETENTION_RECOMMENDATION, question, customer_id, confidence=0.8)
        if any(term in lowered for term in ("email", "mail", "message", "redige", "rédige", "envoie")):
            return self._decision_for(IntentType.EMAIL_DRAFT, question, customer_id)
        if any(term in lowered for term in ("risque", "risk", "score", "churn", "attrition")):
            if self._asks_for_churn_definition(lowered):
                return self._decision_for(IntentType.GENERAL_KNOWLEDGE, question, customer_id)
            return self._decision_for(IntentType.CHURN_PREDICTION, question, customer_id)
        if any(term in lowered for term in ("pourquoi", "why", "explique", "facteur", "celui-ci")):
            return self._decision_for(IntentType.CHURN_EXPLANATION, question, customer_id)
        if any(term in lowered for term in ("faire", "action", "recommande", "retenir")):
            return self._decision_for(IntentType.RETENTION_RECOMMENDATION, question, customer_id)
        if any(word in lowered for word in ("bonjour", "hello", "salut", "churn")):
            if any(word in lowered for word in ("bonjour", "hello", "salut")):
                return self._decision_for(IntentType.UNKNOWN, question, customer_id, confidence=1.0)
            return self._decision_for(IntentType.GENERAL_KNOWLEDGE, question, customer_id)
        return self._decision_for(IntentType.UNKNOWN, question, customer_id, confidence=0.5)

    @staticmethod
    def _decision_for(
        intent: IntentType,
        question: str,
        customer_id: str | None,
        *,
        confidence: float = 1.0,
        mode: str = "deterministic",
        reason: str | None = None,
    ) -> RoutingDecision:
        agents_by_intent = {
            IntentType.CUSTOMER_PROFILE: ["CustomerProfileAgent"],
            IntentType.CHURN_PREDICTION: ["CustomerProfileAgent", "ChurnPredictionAgent"],
            IntentType.CHURN_EXPLANATION: [
                "CustomerProfileAgent",
                "ChurnPredictionAgent",
                "ExplainabilityAgent",
            ],
            IntentType.RETENTION_RECOMMENDATION: [
                "CustomerProfileAgent",
                "ChurnPredictionAgent",
                "ExplainabilityAgent",
                "StrategyRAGAgent",
                "RetentionAdvisorAgent",
            ],
            IntentType.EMAIL_DRAFT: [
                "CustomerProfileAgent",
                "ChurnPredictionAgent",
                "ExplainabilityAgent",
                "StrategyRAGAgent",
                "RetentionAdvisorAgent",
                "EmailDraftingAgent",
            ],
            IntentType.SQL_ANALYSIS: ["SQLAgent"],
            IntentType.KPI_ANALYSIS: ["KPIAgent"],
            IntentType.VISUALIZATION: ["SQLAgent", "DataVisualizationAgent"],
            IntentType.GENERAL_KNOWLEDGE: ["StrategyRAGAgent"],
            IntentType.UNKNOWN: ["SupervisorAgent"],
        }
        tools_by_intent = {
            IntentType.CUSTOMER_PROFILE: ["CustomerProfileTool"],
            IntentType.CHURN_PREDICTION: ["CustomerProfileTool", "ChurnPredictionTool"],
            IntentType.CHURN_EXPLANATION: [
                "CustomerProfileTool",
                "ChurnPredictionTool",
                "ExplainabilityTool",
            ],
            IntentType.RETENTION_RECOMMENDATION: [
                "CustomerProfileTool",
                "ChurnPredictionTool",
                "ExplainabilityTool",
                "StrategyRAGTool",
                "RetentionTool",
            ],
            IntentType.EMAIL_DRAFT: [
                "CustomerProfileTool",
                "ChurnPredictionTool",
                "ExplainabilityTool",
                "StrategyRAGTool",
                "RetentionTool",
                "EmailDraftingTool",
            ],
            IntentType.SQL_ANALYSIS: ["SQLTool"],
            IntentType.KPI_ANALYSIS: ["KPITool"],
            IntentType.VISUALIZATION: ["SQLTool", "VisualizationTool"],
            IntentType.GENERAL_KNOWLEDGE: ["StrategyRAGTool"],
            IntentType.UNKNOWN: [],
        }
        return RoutingDecision(
            intent=intent,
            customer_id=customer_id,
            required_agents=agents_by_intent[intent],
            required_tools=tools_by_intent[intent],
            confidence=confidence,
            mode=mode,  # type: ignore[arg-type]
            reason=reason or f"Deterministic route for: {question[:120]}",
        )

    @staticmethod
    def _legacy_to_intent(intent: str) -> IntentType:
        return {
            "customer_profile": IntentType.CUSTOMER_PROFILE,
            "retention": IntentType.RETENTION_RECOMMENDATION,
            "strategy": IntentType.GENERAL_KNOWLEDGE,
            "kpi": IntentType.KPI_ANALYSIS,
            "visualization": IntentType.VISUALIZATION,
            "email": IntentType.EMAIL_DRAFT,
            "data_count": IntentType.SQL_ANALYSIS,
            "data_query": IntentType.SQL_ANALYSIS,
        }.get(intent, IntentType.UNKNOWN)

    @staticmethod
    def _extract_customer_id(question: str) -> str | None:
        """Extract a RetainFlow customer identifier from a natural-language question."""
        match = re.search(r"\bCUST[_-]\d+\b", question, flags=re.IGNORECASE)
        if match:
            return match.group(0).replace("-", "_").upper()
        short_match = re.search(r"\bC-(\d+)\b", question, flags=re.IGNORECASE)
        if short_match:
            return f"CUST_{int(short_match.group(1)):06d}"
        return None

    @staticmethod
    def _asks_for_data_count(lowered_question: str) -> bool:
        count_terms = ("combien", "nombre", "count", "volume", "total")
        customer_terms = ("client", "clients", "customer", "customers", "donnee client", "donnée client")
        database_terms = ("base", "database", "table", "donnee", "donnée")
        return (
            any(term in lowered_question for term in count_terms)
            and any(term in lowered_question for term in customer_terms)
            and any(term in lowered_question for term in database_terms)
        )

    @staticmethod
    def _asks_for_data_query(lowered_question: str) -> bool:
        customer_terms = ("client", "clients", "customer", "customers")
        data_terms = ("quel", "quels", "liste", "lister", "montre", "affiche", "trouve", "cherche", "ville", "region", "région", "agence")
        churn_terms = ("churn", "risque", "priorite", "priorité", "susceptible", "retention", "rétention")
        return (
            any(term in lowered_question for term in customer_terms)
            and any(term in lowered_question for term in data_terms)
            and not any(term in lowered_question for term in churn_terms)
        )

    @staticmethod
    def _asks_for_retention_ranking(lowered_question: str) -> bool:
        ranking_terms = (
            "priorite",
            "priorité",
            "prioritaires",
            "susceptibles",
            "a risque",
            "à risque",
            "risque de churn",
            "churn",
            "attrition",
            "traiter",
            "contacter",
        )
        customer_terms = ("client", "clients", "customer", "customers", "assure", "assuré", "assures", "assurés")
        return any(term in lowered_question for term in ranking_terms) and any(
            term in lowered_question for term in customer_terms
        )

    @staticmethod
    def _asks_for_churn_definition(lowered_question: str) -> bool:
        return "churn" in lowered_question and any(
            term in lowered_question
            for term in (
                "qu'est-ce",
                "qu’est-ce",
                "qu est-ce",
                "qu est ce",
                "c'est quoi",
                "c est quoi",
                "definition",
                "définition",
                "what is",
            )
        )

    @staticmethod
    def _is_greeting(lowered_question: str) -> bool:
        normalized = lowered_question.strip(" .!?")
        return normalized in {"bonjour", "hello", "salut", "bonsoir"}
