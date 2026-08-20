# Graph-RAG Incident Assistant

Phase 1 scaffold: deterministic (AST-based) code graph construction + Neo4j ingestion.

## Why deterministic parsing, not LLM extraction?

See the AST-vs-LLM-KG benchmark paper (arXiv 2601.08773): LLM-mediated graph
construction is ~20-45x more expensive, much slower, and silently drops
~30% of files compared to deterministic static parsing. This project builds
the *structural* graph via Python's `ast` module, and reserves the LLM
(Gemini) for semantic enrichment and reasoning on top of the already-correct
structure (Phases 2 and 4).

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then fill in your Neo4j + Gemini credentials
```

## Run Phase 1

Quick test without touching the database:
```bash
python -m graph_builder.run_ingest --repo-path /path/to/target/repo --skip-ingest
```

Full run (parses + loads into Neo4j):
```bash
python -m graph_builder.run_ingest --repo-path /path/to/target/repo --stats-out docs/phase1_stats.json
```

This prints (and optionally saves) parse time, Neo4j ingestion time, and
node/edge counts -- keep these numbers, they feed directly into the Phase 5
evaluation comparison table (construction time, coverage, cost vs. an
LLM-extracted graph baseline).

## Project structure

```
graph_builder/    Phase 1 - AST parsing + Neo4j ingestion
enrichment/        Phase 2 - Gemini-based semantic enrichment (TODO)
incident_memory/  Phase 3 - historical incident storage/retrieval (TODO)
retrieval/         Phase 4 - query pipeline + reasoning (TODO)
api/                Phase 4 - FastAPI backend (TODO)
eval/               Phase 5/6 - test suite, metrics, ablations (TODO)
docs/               architecture notes, weekly logs, decision log
```
