RETAINFLOW AGENT EVALUATION
===========================

Supervisor
-----------
Routing Accuracy                 1.0
Agent Precision                  0.7881
Agent Recall                     1.0
Agent F1                         0.8712
Unnecessary Agent Call Rate      0.0
Missing Agent Rate               0.0

Tools
-----
Tool Selection Accuracy          1.0
Tool Call Success Rate           1.0
Invalid Tool Call Rate           0.0
Missing Tool Call Rate           0.0
Redundant Tool Call Rate         0.0

RAG
---
Precision At 5                   0.25
Recall At 5                      1.0
Hit Rate At 5                    1.0
Mrr                              1.0
Ndcg                             1.0
Context Precision                0.25
Context Recall                   1.0

Churn Model
-----------
Status                           AVAILABLE
Rows                             60000
Roc Auc                          0.8051
Pr Auc                           0.3847
Precision                        0.2955
Recall                           0.0515
F1                               0.0877
Log Loss                         0.354
Brier Score                      0.1051
Confusion Matrix                 [[51710, 906], [7004, 380]]
Recall At Top 10 Pct             0.1884
Lift At Top 10 Pct               1.8838

Agent Response
--------------
Groundedness                     0.8333
Unsupported Claim Rate           0.0
Hallucination Rate               0.0

Reliability
-----------
Routing Score                    0.9091
Tool Score                       1.0
Rag Score                        1.0
Groundedness Score               1.0
Error Rate                       0.0
End-to-end Routing Pass Rate     100.00%

Performance
-----------
Latency P50 Ms                   13.5
Latency P95 Ms                   28.5
Latency P99 Ms                   31.3

Cost
----
Llm Calls Per Request            NOT_AVAILABLE
Tokens Per Request               NOT_AVAILABLE
Token Cost                       NOT_AVAILABLE
Reason                           The current local traces do not include provider token usage.

Audit Missing Items
-------------------
- Native CrewAI task telemetry
- Customer-level SHAP values aligned by observation/model version
- LLM token usage/cost capture
- Persistent evaluation history dashboard
