# Evaluation agentique RetainFlow

Ce module evalue le systeme multi-agent separement du modele ML.

## Ce qui est evalue rapidement

- routage du Supervisor;
- precision/recall/F1 de selection des agents;
- selection et succes des tools;
- retrieval RAG avec Precision@K, Recall@K, Hit Rate@K, MRR, nDCG;
- coherence minimale de la reponse finale avec les traces;
- latence des runs de fixture;
- metriques ML independantes depuis `data/raw/retainflow_csv/churn_label.csv`.

## Ce qui reste volontairement NOT AVAILABLE

- cout et tokens LLM si le provider ne remonte pas d'usage;
- SHAP local par client tant que les valeurs SHAP par observation ne sont pas persistees;
- telemetry native CrewAI tant que les tasks CrewAI ne publient pas leurs evenements detailles;
- evaluation live PostgreSQL si le service local n'est pas demarre.

## Commandes

```bash
make eval-agentic
```

Le runner ecrit:

- `evaluation/reports/agentic_evaluation_report.md`
- `evaluation/reports/agentic_evaluation_report.json`

Les tests rapides restent:

```bash
make test
```

Les appels LLM payants et benchmarks live doivent rester hors CI rapide.
