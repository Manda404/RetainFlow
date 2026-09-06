"""FastAPI app exposing RetainFlow agents to a local frontend."""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from retainflow.api.chat_service import AgentAPIService
from retainflow.api.schemas import (
    ChatRequest,
    ChatResponse,
    RAGSearchRequest,
    ReadinessResponse,
    SQLRequest,
)
from retainflow.config import load_churn_model_config
from retainflow.crews import RetentionCrewOrchestrator
from retainflow.logging import get_logger
from retainflow.rag import StrategyDocumentLoader
from retainflow.tools.sql_tool import SQLTool

logger = get_logger(__name__)


def get_agent_service() -> AgentAPIService:
    """Return the cached AgentAPIService built from the project YAML config."""
    return _cached_agent_service()


@lru_cache(maxsize=1)
def _cached_agent_service() -> AgentAPIService:
    config = load_churn_model_config("config/churn_model.yml")
    return AgentAPIService(config)


AgentServiceDep = Annotated[AgentAPIService, Depends(get_agent_service)]


def create_app() -> FastAPI:
    """Create the RetainFlow API application."""
    app = FastAPI(
        title="RetainFlow Agent API",
        description="Local API for RetainFlow retention agents, PostgreSQL, RAG, SHAP, and visuals.",
        version="0.1.0",
    )
    allowed_origins = [
        origin.strip()
        for origin in os.getenv("RETAINFLOW_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
        if origin.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        """Backward-compatible liveness endpoint."""
        return {"status": "ok", "service": "retainflow-agent-api", "version": "0.1.0"}

    @app.get("/health/live")
    def health_live() -> dict[str, str]:
        """Return process liveness without touching external systems."""
        return {"status": "ok", "service": "retainflow-agent-api", "version": "0.1.0"}

    @app.get("/health/ready", response_model=ReadinessResponse)
    def health_ready() -> dict[str, str]:
        """Return dependency readiness using cheap checks only."""
        config = load_churn_model_config("config/churn_model.yml")
        database = "ok"
        try:
            SQLTool(config, default_limit=1).query("SELECT 1 AS ready", limit=1)
        except Exception:
            database = "unavailable"

        rag_index = "ok" if StrategyDocumentLoader("data/docs/strategy_marketing").load() else "unavailable"
        crewai = "ok" if RetentionCrewOrchestrator._crewai_available() else "unavailable"
        model_scoring_mode = "persisted"
        status = "ready" if database == "ok" and rag_index == "ok" and crewai == "ok" else "degraded"
        return {
            "status": status,
            "database": database,
            "rag_index": rag_index,
            "crewai": crewai,
            "model_scoring_mode": model_scoring_mode,
        }

    @app.post("/chat", response_model=ChatResponse)
    def chat(
        request: ChatRequest,
        service: AgentServiceDep,
    ) -> dict:
        """Run the supervisor agent for a natural-language message."""
        try:
            return service.chat(request.message, limit=request.limit)
        except Exception as exc:
            logger.exception("Chat request failed")
            raise HTTPException(status_code=400, detail="RetainFlow could not process this chat request.") from exc

    @app.get("/customers/{customer_id}/profile", response_model=ChatResponse)
    def customer_profile(
        customer_id: str,
        service: AgentServiceDep,
    ) -> dict:
        """Return a customer profile assembled from PostgreSQL."""
        try:
            return service.customer_profile(customer_id)
        except Exception as exc:
            logger.exception("Customer profile request failed")
            raise HTTPException(status_code=400, detail="RetainFlow could not load this customer profile.") from exc

    @app.post("/rag/search", response_model=ChatResponse)
    def rag_search(
        request: RAGSearchRequest,
        service: AgentServiceDep,
    ) -> dict:
        """Search targeted marketing strategy documents."""
        try:
            return service.rag_search(request.query, top_k=request.top_k)
        except Exception as exc:
            logger.exception("RAG search request failed")
            raise HTTPException(status_code=400, detail="RetainFlow could not search the knowledge base.") from exc

    @app.post("/sql/query", response_model=ChatResponse)
    def sql_query(
        request: SQLRequest,
        service: AgentServiceDep,
    ) -> dict:
        """Execute a read-only SQL query through SQLTool guardrails."""
        if os.getenv("RETAINFLOW_ENABLE_SQL_ENDPOINT", "false").lower() != "true":
            raise HTTPException(status_code=403, detail="The SQL endpoint is disabled.")
        try:
            return service.sql_query(request.sql, limit=request.limit)
        except Exception as exc:
            logger.exception("SQL request failed")
            raise HTTPException(status_code=400, detail="RetainFlow rejected or failed this SQL query.") from exc

    return app


app = create_app()


def main() -> None:
    """Run the API locally with Uvicorn."""
    host = os.getenv("RETAINFLOW_API_HOST", "127.0.0.1")
    port = int(os.getenv("RETAINFLOW_API_PORT", "8000"))
    uvicorn.run(
        "retainflow.api.app:app",
        host=host,
        port=port,
        reload=False,
    )


if __name__ == "__main__":
    main()
