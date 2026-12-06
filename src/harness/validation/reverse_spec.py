"""多言語対応 仕様復元コードグラフ生成・ID採番・旧新比較モジュール（Reverse Spec Flow 移植）。

@file src/harness/validation/reverse_spec.py
@description 任意の言語のソースツリーを走査して 100% 網羅の分母（`recovery/code-graph.json`）を
    生成し、衝突しない次期 `SPEC-XXX` ID の採番、および旧新システムの独立解析結果の差分分類
    （移植漏れ / 回帰バグ候補 / 意図的な変更 / 新規機能 等）を支援する。

Why:
    参照元の Unity C# 専用コードグラフを言語非依存に再構築し、Python / JS / TS / Go / C# /
    その他言語でも「主要ファイルだけ見て終わりにしない」根拠付き仕様復元を実現するため。
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from harness.core.config import load_project_profile
from harness.core.paths import normalize_rel_path
from harness.validation.spec_validator import split_frontmatter

PY_SYMBOL_RE = re.compile(r"^\s*(?:class|def|async\s+def)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
JS_SYMBOL_RE = re.compile(
    r"(?:export\s+)?(?:async\s+)?(?:function|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)|(?:export\s+)?const\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?\("
)
GO_SYMBOL_RE = re.compile(r"^\s*(?:func(?:\s*\([^)]*\))?\s+([A-Za-z_][A-Za-z0-9_]*)|type\s+([A-Za-z_][A-Za-z0-9_]*)\s+struct)", re.MULTILINE)
CS_SYMBOL_RE = re.compile(r"\b(?:class|interface|struct|record)\s+([A-Za-z_][A-Za-z0-9_]*)")
ROUTE_RE = re.compile(r"""(?:app|router)\.(?:get|post|put|patch|delete)\s*\(\s*["']([^"']+)["']""", re.I)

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


def _extract_symbols(path: Path, text: str) -> list[str]:
    suffix = path.suffix.lower()
    if suffix == ".py":
        return sorted(set(PY_SYMBOL_RE.findall(text)))
    if suffix in {".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx"}:
        found = []
        for g1, g2 in JS_SYMBOL_RE.findall(text):
            if g1 or g2:
                found.append(g1 or g2)
        return sorted(set(found))
    if suffix == ".go":
        found = []
        for g1, g2 in GO_SYMBOL_RE.findall(text):
            if g1 or g2:
                found.append(g1 or g2)
        return sorted(set(found))
    if suffix == ".cs":
        return sorted(set(CS_SYMBOL_RE.findall(text)))
    return []


def build_code_graph(repo_root: Path, output_path: Path | None = None) -> dict[str, Any]:
    """プロジェクトのソースツリーを走査し、技術非依存のコードグラフ JSON を生成する。"""
    profile = load_project_profile(repo_root)
    modules: list[dict[str, Any]] = []
    ignored_dirs = {".git", ".venv", "node_modules", "__pycache__", "dist", "build", "artifacts", "site"}

    for src_root in profile.paths.source_roots:
        base = repo_root / normalize_rel_path(src_root)
        if not base.is_dir():
            continue
        for file_path in sorted(base.rglob("*")):
            if not file_path.is_file() or file_path.is_symlink():
                continue
            if any(part in ignored_dirs for part in file_path.parts):
                continue
            try:
                raw = file_path.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                continue
            text = raw.decode("utf-8", errors="replace")
            modules.append(
                {
                    "path": file_path.relative_to(repo_root).as_posix(),
                    "extension": file_path.suffix.lower(),
                    "line_count": len(text.splitlines()),
                    "symbols": _extract_symbols(file_path, text),
                    "routes": sorted(set(ROUTE_RE.findall(text))),
                    "spec_status": "observed_unextracted",
                }
            )

    graph: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "project": profile.project.name,
        "languages": profile.project.languages,
        "totals": {
            "modules": len(modules),
            "total_lines": sum(int(m["line_count"]) for m in modules),
            "total_symbols": sum(len(m["symbols"]) for m in modules),
        },
        "modules": modules,
    }

    target = output_path or (repo_root / "recovery" / "code-graph.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return graph


def next_spec_id(repo_root: Path, prefix: str = "SPEC") -> str:
    """正式仕様ディレクトリ内の既存 ID を走査し、衝突しない次の連番 ID を返す。"""
    profile = load_project_profile(repo_root)
    specs_dir = repo_root / normalize_rel_path(profile.paths.specs_dir)
    max_num = 0
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$")

    if specs_dir.is_dir():
        for md_file in specs_dir.rglob("*.md"):
            raw_fm, _, err = split_frontmatter(md_file.read_text(encoding="utf-8", errors="replace"))
            if err or not raw_fm:
                continue
            match = pattern.match(str(raw_fm.get("spec_id", "")))
            if match:
                max_num = max(max_num, int(match.group(1)))
    return f"{prefix}-{max_num + 1:03d}"


def compare_code_graphs(legacy_graph: dict[str, Any], target_graph: dict[str, Any]) -> dict[str, Any]:
    """独立解析した旧システムと新システムのコードグラフからシンボル・ルート差分を抽出する。

    Why:
        要件25に従い、旧システムを無条件に正とみなさず、まずは独立した機械差分として
        「旧のみ（移植漏れ候補）」「新のみ（新規機能候補）」「共通」を整理する。
    """
    legacy_modules: list[dict[str, Any]] = list(legacy_graph.get("modules", []))
    target_modules: list[dict[str, Any]] = list(target_graph.get("modules", []))
    legacy_syms = {sym for m in legacy_modules for sym in m.get("symbols", [])}
    target_syms = {sym for m in target_modules for sym in m.get("symbols", [])}
    legacy_routes = {rt for m in legacy_modules for rt in m.get("routes", [])}
    target_routes = {rt for m in target_modules for rt in m.get("routes", [])}
    return {
        "only_in_legacy_symbols": sorted(legacy_syms - target_syms),
        "only_in_target_symbols": sorted(target_syms - legacy_syms),
        "shared_symbols": sorted(legacy_syms & target_syms),
        "only_in_legacy_routes": sorted(legacy_routes - target_routes),
        "only_in_target_routes": sorted(target_routes - legacy_routes),
        "classification_categories": [
            "migration_gap",
            "regression_candidate",
            "intentional_change",
            "new_feature",
            "architecture_change",
            "stale_doc_mismatch",
            "contradiction",
            "unknown",
        ],
    }
