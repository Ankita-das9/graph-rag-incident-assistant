"""
run_ingest.py

Entry point for Phase 1: parse a repository and load it into Neo4j.

Usage:
    python -m graph_builder.run_ingest --repo-path /path/to/target/repo

Requires NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD to be set (via .env / shell env).
Prints a summary block at the end -- copy these numbers into
docs/results.md for the Phase 5 benchmarking comparison table
(construction time, node/edge counts, file coverage).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from graph_builder.ast_parser import parse_repository
from graph_builder.neo4j_ingest import Neo4jIngestor


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Parse a repo and load it into Neo4j.")
    parser.add_argument("--repo-path", required=True, help="Path to the target codebase")
    parser.add_argument(
        "--skip-ingest",
        action="store_true",
        help="Only run the parser and print stats; don't write to Neo4j "
             "(useful for quick local testing without DB credentials).",
    )
    parser.add_argument(
        "--stats-out",
        default=None,
        help="Optional path to write a JSON stats file (for eval/results tracking).",
    )
    args = parser.parse_args()

    repo_path = Path(args.repo_path)
    if not repo_path.exists():
        print(f"Error: repo path {repo_path} does not exist", file=sys.stderr)
        sys.exit(1)

    print(f"Parsing {repo_path} ...")
    result = parse_repository(str(repo_path))

    coverage = 1.0 - (result.files_skipped / result.files_scanned) if result.files_scanned else 0.0

    stats = {
        "repo_path": str(repo_path),
        "files_scanned": result.files_scanned,
        "files_skipped": result.files_skipped,
        "file_coverage": round(coverage, 4),
        "parse_seconds": round(result.elapsed_seconds, 3),
        "files_node_count": len(result.files),
        "function_node_count": len(result.functions),
        "import_edge_count": len(result.imports),
        "call_edge_count": len(result.calls),
    }

    if args.skip_ingest:
        print("Skipping Neo4j ingestion (--skip-ingest set).")
    else:
        print("Ingesting into Neo4j ...")
        with Neo4jIngestor() as ingestor:
            ingestor.ensure_constraints()
            ingest_stats = ingestor.ingest(result)
        stats["ingestion_seconds"] = round(ingest_stats["ingestion_seconds"], 3)

    print(json.dumps(stats, indent=2))

    if args.stats_out:
        Path(args.stats_out).write_text(json.dumps(stats, indent=2))
        print(f"Stats written to {args.stats_out}")


if __name__ == "__main__":
    main()
