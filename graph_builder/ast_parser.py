"""
ast_parser.py

Deterministic, static-analysis-based graph extraction for Python codebases.

Design rationale (see docs/decisions.md): we build the structural graph via
Python's built-in `ast` module rather than an LLM, following the finding in
the AST-vs-LLM-KG benchmark paper (arXiv 2601.08773) that deterministic
parsing is faster, cheaper, and more complete than LLM-mediated graph
construction. The LLM (Gemini) is reserved for semantic enrichment
(Phase 2) and reasoning (Phase 4), not structural extraction.

This module produces a plain-Python intermediate representation
(dicts / dataclasses) that neo4j_ingest.py then pushes into Neo4j.
Keeping parsing and ingestion separate means you can unit-test the parser
without a live database connection.
"""

from __future__ import annotations

import ast
import os
import time
from dataclasses import dataclass, field
from pathlib import Path


# ---------------------------------------------------------------------------
# Data model (intermediate representation)
# ---------------------------------------------------------------------------

@dataclass
class FileNode:
    path: str              # relative path from repo root, used as unique key
    module_name: str        # dotted module name, e.g. "graph_builder.ast_parser"
    loc: int                # lines of code, useful for later stats/benchmarks


@dataclass
class FunctionNode:
    qualified_name: str     # e.g. "graph_builder.ast_parser.parse_repository"
    name: str                # short name, e.g. "parse_repository"
    file_path: str           # which file it's defined in (FK to FileNode.path)
    kind: str                # "function" | "method" | "class"
    lineno: int


@dataclass
class ImportEdge:
    src_file: str            # file path doing the importing
    target_module: str       # dotted name of the imported module (may be external)


@dataclass
class CallEdge:
    caller: str               # qualified name of the calling function
    callee_name: str          # best-effort name of the called function (unresolved
                               # calls, e.g. to external libs, are kept as plain names)


@dataclass
class ParseResult:
    files: list[FileNode] = field(default_factory=list)
    functions: list[FunctionNode] = field(default_factory=list)
    imports: list[ImportEdge] = field(default_factory=list)
    calls: list[CallEdge] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    files_scanned: int = 0
    files_skipped: int = 0  # files that failed to parse (syntax errors etc.)


# ---------------------------------------------------------------------------
# Per-file AST visitor
# ---------------------------------------------------------------------------

class _FileVisitor(ast.NodeVisitor):
    """Walks a single file's AST and collects functions, imports, and calls."""

    def __init__(self, module_name: str, file_path: str):
        self.module_name = module_name
        self.file_path = file_path
        self.functions: list[FunctionNode] = []
        self.imports: list[ImportEdge] = []
        self.calls: list[CallEdge] = []
        self._scope_stack: list[str] = []  # tracks nested function/class qualified names

    # -- imports --------------------------------------------------------

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.append(ImportEdge(self.file_path, alias.name))
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        for alias in node.names:
            target = f"{module}.{alias.name}" if module else alias.name
            self.imports.append(ImportEdge(self.file_path, target))
        self.generic_visit(node)

    # -- functions / classes ---------------------------------------------

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        qualified = self._qualify(node.name)
        self.functions.append(
            FunctionNode(qualified, node.name, self.file_path, "class", node.lineno)
        )
        self._scope_stack.append(node.name)
        self.generic_visit(node)
        self._scope_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._handle_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._handle_function(node)

    def _handle_function(self, node) -> None:
        qualified = self._qualify(node.name)
        kind = "method" if self._scope_stack else "function"
        self.functions.append(
            FunctionNode(qualified, node.name, self.file_path, kind, node.lineno)
        )
        self._scope_stack.append(node.name)
        # Walk the function body looking for Call nodes, recording edges
        # from this function to whatever it calls.
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                callee = self._call_name(child)
                if callee:
                    self.calls.append(CallEdge(qualified, callee))
        self.generic_visit(node)
        self._scope_stack.pop()

    def _qualify(self, name: str) -> str:
        prefix = ".".join(self._scope_stack)
        base = f"{self.module_name}.{prefix}.{name}" if prefix else f"{self.module_name}.{name}"
        return base

    @staticmethod
    def _call_name(node: ast.Call) -> str | None:
        """Best-effort extraction of a call target's name (unresolved, i.e. we
        don't try to fully qualify calls to imported symbols here — that
        resolution step can be added later as an enrichment pass)."""
        func = node.func
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            return func.attr
        return None


# ---------------------------------------------------------------------------
# Repository-level orchestration
# ---------------------------------------------------------------------------

def _path_to_module_name(repo_root: Path, file_path: Path) -> str:
    rel = file_path.relative_to(repo_root).with_suffix("")
    parts = [p for p in rel.parts if p != "__init__"]
    return ".".join(parts) if parts else file_path.stem


def parse_repository(repo_path: str, exclude_dirs: set[str] | None = None) -> ParseResult:
    """
    Walks `repo_path` for .py files, parses each with `ast`, and returns a
    ParseResult containing all extracted nodes/edges plus timing info.

    Timing and coverage stats (files_scanned vs files_skipped) are recorded
    deliberately -- Phase 5/6 evaluation reuses these numbers to reproduce
    the construction-time / coverage comparison table from the AST-vs-LLM-KG
    benchmark paper.
    """
    exclude_dirs = exclude_dirs or {".git", "__pycache__", "venv", ".venv", "node_modules"}
    repo_root = Path(repo_path).resolve()
    result = ParseResult()

    start = time.perf_counter()

    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in exclude_dirs]
        for fname in filenames:
            if not fname.endswith(".py"):
                continue

            fpath = Path(dirpath) / fname
            rel_path = str(fpath.relative_to(repo_root))
            result.files_scanned += 1

            try:
                source = fpath.read_text(encoding="utf-8", errors="ignore")
                tree = ast.parse(source, filename=rel_path)
            except (SyntaxError, UnicodeDecodeError):
                result.files_skipped += 1
                continue

            module_name = _path_to_module_name(repo_root, fpath)
            loc = source.count("\n") + 1

            result.files.append(FileNode(rel_path, module_name, loc))

            visitor = _FileVisitor(module_name, rel_path)
            visitor.visit(tree)

            result.functions.extend(visitor.functions)
            result.imports.extend(visitor.imports)
            result.calls.extend(visitor.calls)

    result.elapsed_seconds = time.perf_counter() - start
    return result


if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "."
    res = parse_repository(target)
    print(f"Scanned {res.files_scanned} files ({res.files_skipped} skipped) "
          f"in {res.elapsed_seconds:.2f}s")
    print(f"Files: {len(res.files)}  Functions/Classes: {len(res.functions)}  "
          f"Imports: {len(res.imports)}  Calls: {len(res.calls)}")
