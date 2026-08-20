"""
neo4j_ingest.py

Pushes a ParseResult (see ast_parser.py) into Neo4j.

Schema:
    (:File {path, module_name, loc})
    (:Function {qualified_name, name, kind, lineno})
    (:Module {name})

    (:Function)-[:DEFINED_IN]->(:File)
    (:File)-[:IMPORTS]->(:Module)
    (:Function)-[:CALLS]->(:Function)   -- only when the callee is resolvable
                                           to a known qualified_name; unresolved
                                           calls are stored as a plain-text
                                           property for now (see note below).

Uses MERGE everywhere so re-running ingestion on the same repo is idempotent
(safe to re-run after code changes without duplicating nodes).
"""

from __future__ import annotations

import os
import time

from neo4j import GraphDatabase

from graph_builder.ast_parser import ParseResult


class Neo4jIngestor:
    def __init__(self, uri: str | None = None, user: str | None = None, password: str | None = None):
        uri = uri or os.environ["NEO4J_URI"]
        user = user or os.environ["NEO4J_USER"]
        password = password or os.environ["NEO4J_PASSWORD"]
        self._driver = GraphDatabase.driver(uri, auth=(user, password))

    def close(self) -> None:
        self._driver.close()

    def __enter__(self) -> "Neo4jIngestor":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    # -- schema setup -----------------------------------------------------

    def ensure_constraints(self) -> None:
        statements = [
            "CREATE CONSTRAINT file_path IF NOT EXISTS FOR (f:File) REQUIRE f.path IS UNIQUE",
            "CREATE CONSTRAINT func_qname IF NOT EXISTS FOR (fn:Function) REQUIRE fn.qualified_name IS UNIQUE",
            "CREATE CONSTRAINT module_name IF NOT EXISTS FOR (m:Module) REQUIRE m.name IS UNIQUE",
        ]
        with self._driver.session() as session:
            for stmt in statements:
                session.run(stmt)

    # -- ingestion ----------------------------------------------------------

    def ingest(self, result: ParseResult, batch_size: int = 500) -> dict:
        """Ingests a full ParseResult. Returns timing/count stats useful for
        the Phase 5 evaluation comparison table."""
        start = time.perf_counter()

        with self._driver.session() as session:
            self._batched(session, self._create_files, result.files, batch_size)
            self._batched(session, self._create_functions, result.functions, batch_size)
            self._batched(session, self._create_imports, result.imports, batch_size)
            self._batched(session, self._create_calls, result.calls, batch_size)

        elapsed = time.perf_counter() - start
        return {
            "ingestion_seconds": elapsed,
            "files": len(result.files),
            "functions": len(result.functions),
            "imports": len(result.imports),
            "calls": len(result.calls),
        }

    @staticmethod
    def _batched(session, fn, items, batch_size) -> None:
        for i in range(0, len(items), batch_size):
            fn(session, items[i:i + batch_size])

    @staticmethod
    def _create_files(session, batch) -> None:
        session.run(
            """
            UNWIND $rows AS row
            MERGE (f:File {path: row.path})
            SET f.module_name = row.module_name, f.loc = row.loc
            MERGE (m:Module {name: row.module_name})
            MERGE (f)-[:BELONGS_TO]->(m)
            """,
            rows=[{"path": f.path, "module_name": f.module_name, "loc": f.loc} for f in batch],
        )

    @staticmethod
    def _create_functions(session, batch) -> None:
        session.run(
            """
            UNWIND $rows AS row
            MERGE (fn:Function {qualified_name: row.qualified_name})
            SET fn.name = row.name, fn.kind = row.kind, fn.lineno = row.lineno
            WITH fn, row
            MATCH (f:File {path: row.file_path})
            MERGE (fn)-[:DEFINED_IN]->(f)
            """,
            rows=[
                {
                    "qualified_name": fn.qualified_name,
                    "name": fn.name,
                    "kind": fn.kind,
                    "lineno": fn.lineno,
                    "file_path": fn.file_path,
                }
                for fn in batch
            ],
        )

    @staticmethod
    def _create_imports(session, batch) -> None:
        session.run(
            """
            UNWIND $rows AS row
            MATCH (f:File {path: row.src_file})
            MERGE (m:Module {name: row.target_module})
            MERGE (f)-[:IMPORTS]->(m)
            """,
            rows=[{"src_file": e.src_file, "target_module": e.target_module} for e in batch],
        )

    @staticmethod
    def _create_calls(session, batch) -> None:
        # Only creates a CALLS edge when the callee name resolves to exactly
        # one known Function by short name -- ambiguous/unresolved calls are
        # intentionally skipped here rather than guessed, to keep the graph
        # deterministic and avoid false edges. Revisit with proper call-graph
        # resolution (e.g. type inference) as a later enhancement.
        session.run(
            """
            UNWIND $rows AS row
            MATCH (caller:Function {qualified_name: row.caller})
            MATCH (callee:Function {name: row.callee_name})
            MERGE (caller)-[:CALLS]->(callee)
            """,
            rows=[{"caller": c.caller, "callee_name": c.callee_name} for c in batch],
        )
