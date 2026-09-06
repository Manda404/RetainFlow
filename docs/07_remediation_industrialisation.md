# RetainFlow Remediation Notes

This note records the production-oriented corrections applied after the technical audit.

## Critical Corrections

- Supervisor routing is now represented by a typed `RoutingDecision` and canonical `IntentType` values.
- The dead customer-specific branch in `SupervisorAgent.answer` was removed.
- Churn thresholds are centralized in `ChurnThresholds`; binary classification and business risk bands are separate concepts.
- Churn prediction serving goes through `ChurnModelService`, which explicitly returns `persisted`, `live`, or `unavailable` scoring modes.
- CrewAI integration is no longer presented as implicit magic: the orchestration emits a CrewAI blueprint, constructs `Agent`, `Task`, `Crew`, and `Process` objects, and calls `kickoff`. If the runtime environment does not provide CrewAI, the trace reports deterministic fallback explicitly.

## Reliability And Safety

- Customer360 profile retrieval uses window functions to select latest snapshot, prediction, queue, and recommendation rows deterministically.
- SQL execution remains read-only, now with table/schema allowlists, one-statement validation, row limits, and a PostgreSQL statement timeout.
- User-derived SQL values in `SQLAgent` are passed as query parameters.
- FastAPI CORS is configured by allowlist, public errors are sanitized, and `/sql/query` is disabled unless `RETAINFLOW_ENABLE_SQL_ENDPOINT=true`.
- Email drafting refuses incomplete or rejected recommendations instead of filling missing business facts with defaults.

## ML, SHAP, And RAG

- `ChurnModelService` validates the serving feature contract and does not claim live CatBoost inference unless model and preprocessing artifacts are available.
- SHAP responses distinguish local explanations from global model context. When local SHAP is unavailable, the response carries a warning rather than presenting global importance as customer-specific evidence.
- RAG retrieval now uses a cached local hybrid index combining lexical TF-IDF and fuzzy char n-gram similarity. Low-confidence retrieval returns an explicit no-procedure-found response.
- Retrieved documents preserve source, content, score, and metadata to keep evidence attached to final responses.

## Remaining Production Work

- Persist CatBoost model and fitted preprocessing artifacts from training, then enable true live scoring in `ChurnModelService`.
- Persist or compute local SHAP values per customer/model/observation/scoring run.
- Move business tool execution fully inside native CrewAI tool calls if strict CrewAI-only execution is required. Today CrewAI owns the control plane; RetainFlow deterministic tools own data, ML, SHAP, RAG, recommendation, and email execution.
- Add authentication and authorization before enabling `/sql/query` outside local trusted development.
