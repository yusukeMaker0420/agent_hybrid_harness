"""Inventory source files and compare two inventories using the public recovery JSON format."""

from __future__ import annotations

import ast
import json
import os
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from harness.core.config import load_project_profile
from harness.core.paths import ensure_within_repo
from harness.validation.spec_validator import split_frontmatter

DiffCategory = Literal[
    "migration_gap",
    "regression_candidate",
    "intentional_change",
    "new_feature",
    "architecture_change",
    "stale_doc_mismatch",
    "contradiction",
    "unknown",
]

_SKIP = frozenset(
    [".git", ".venv", "node_modules", "__pycache__", "dist", "build", "artifacts", "site"]
)
_WEB = frozenset([".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"])
_ROUTE = re.compile(
    r"""\b(?:router|app)\.(?:post|delete|get|patch|put)\s*\(\s*(['"])([^'"]+)\1""", re.I
)
_DECLARATIONS = {
    ".py": (r"^\s*(?:def|async\s+def|class)\s+([^\W\d]\w*)",),
    "web": (
        r"\b(?:class|function)\s+([a-zA-Z_$][\w$]*)",
        r"\bconst\s+([a-zA-Z_$][\w$]*)\s*=\s*(?:async\s*)?\(",
    ),
    ".cs": (r"\b(?:interface|record|class|struct)\s+([^\W\d]\w*)",),
    ".go": (r"^\s*type\s+(\w+)\s+struct\b", r"^\s*func\s*(?:\([^)]*\)\s*)?(\w+)\s*\("),
}


def _names(extension: str, source: str) -> list[str]:
    if extension == ".py":
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            # Incomplete files still contribute to the inventory.
            pass
        else:
            return sorted(
                {
                    node.name
                    for node in ast.walk(tree)
                    if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
                }
            )
    language = "web" if extension in _WEB else extension
    names: set[str] = set()
    for rule in _DECLARATIONS.get(language, ()):
        names.update(re.findall(rule, source, flags=re.MULTILINE))
    return sorted(names)


@dataclass(frozen=True)
class _Module:
    path: str
    extension: str
    line_count: int
    symbols: list[str]
    routes: list[str]
    spec_status: str = "observed_unextracted"


def _inventory(root: Path, sources: list[str], destination: Path) -> Iterator[_Module]:
    visited: set[Path] = set()
    for folder in sources:
        base = ensure_within_repo(root, folder)
        if _SKIP.intersection(base.relative_to(root).parts):
            continue
        for current, dirs, files in os.walk(base):
            here = Path(current)
            dirs[:] = sorted(set(dirs) - _SKIP)
            for name in files:
                path = here / name
                if (
                    path in visited
                    or path == destination
                    or path.is_symlink()
                    or not path.is_file()
                ):
                    continue
                try:
                    raw = ensure_within_repo(root, path).read_bytes()
                except (ValueError, OSError):
                    continue
                visited.add(path)
                if 0 in raw:
                    continue
                text = raw.decode("utf-8", errors="replace")
                ext = path.suffix.lower()
                yield _Module(
                    path.relative_to(root).as_posix(),
                    ext,
                    len(text.splitlines()),
                    _names(ext, text),
                    sorted({m[2] for m in _ROUTE.finditer(text)}),
                )


def build_code_graph(repo_root: Path, output_path: Path | None = None) -> dict[str, Any]:
    root = repo_root.resolve()
    config = load_project_profile(root)
    destination = output_path or ensure_within_repo(root, "recovery/code-graph.json")
    modules = list(_inventory(root, config.paths.source_roots, destination.resolve()))
    modules.sort(key=lambda item: Path(item.path))
    graph = dict(
        generated_at=datetime.now(UTC).isoformat(),
        project=config.project.name,
        languages=config.project.languages,
        modules=[asdict(item) for item in modules],
        totals=dict(
            modules=len(modules),
            total_lines=sum(item.line_count for item in modules),
            total_symbols=sum(len(item.symbols) for item in modules),
        ),
    )
    destination.parent.mkdir(exist_ok=True, parents=True)
    with destination.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(graph, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    return graph


def next_spec_id(repo_root: Path, prefix: str = "SPEC") -> str:
    folder = ensure_within_repo(repo_root, load_project_profile(repo_root).paths.specs_dir)
    serial = 1
    for doc in folder.rglob("*.md"):
        if doc.is_symlink() or not doc.is_file():
            continue
        metadata, _, error = split_frontmatter(doc.read_text(encoding="utf-8", errors="replace"))
        if metadata and not error:
            namespace, separator, digits = str(metadata.get("spec_id", "")).rpartition("-")
            if separator and namespace == prefix and digits.isdecimal():
                serial = max(serial, int(digits) + 1)
    return f"{prefix}-{serial:03d}"


def compare_code_graphs(
    legacy_graph: dict[str, Any], target_graph: dict[str, Any]
) -> dict[str, Any]:
    """Report observed differences. Their business meaning requires independent review."""
    result = {"classification_categories": list(get_args(DiffCategory))}
    for key in ("routes", "symbols"):
        before, after = (
            {value for module in graph.get("modules", ()) for value in module.get(key, ())}
            for graph in (legacy_graph, target_graph)
        )
        result[f"only_in_legacy_{key}"] = sorted(before.difference(after))
        result[f"only_in_target_{key}"] = sorted(after.difference(before))
        if key == "symbols":
            result["shared_symbols"] = sorted(before.intersection(after))
    return result
