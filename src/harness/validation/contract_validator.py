"""DB・API・データ契約検証モジュール（JSON Schema / OpenAPI / SQLite 対応）。

@file src/harness/validation/contract_validator.py
@description 参照元の deterministic_checks から汎用データ契約検証を抽出し、
    操作別データ連携マトリクス（既定 `docs/contracts/data-mapping.yaml`）に基づく項目欠落・
    型不一致・必須/NULL/デフォルト不整合、および破壊的SQLマイグレーション候補を検出する。

Why:
    要件20「DBを利用しないプロジェクトにDB関連の検証を強制しないこと」に従い、
    契約やDBが存在しないプロジェクトでは `NOT_APPLICABLE` を返し、
    存在するプロジェクトでは厳格にスキーマ整合性を検証するため。
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from harness.core.config import load_project_profile
from harness.core.paths import ensure_within_repo, normalize_rel_path

CheckStatus = Literal["PASS", "FAIL", "BLOCKED", "NOT_APPLICABLE"]
ContractFinding = tuple[str, CheckStatus, str, list[Path]]
CONTRACT_MATRIX_REL = "docs/contracts/data-mapping.yaml"


def contract_matrix_rel(contracts_dir: str) -> str:
    """contracts_dir 設定に応じた data-mapping.yaml の相対パスを返す。

    Why:
        既定を docs/contracts/ へ統一しつつ、既存プロジェクトで contracts_dir を
        ルート contracts/ 等へ明示設定している場合も同じ検証ロジックで参照できるようにするため。
    """
    return f"{normalize_rel_path(contracts_dir).rstrip('/')}/data-mapping.yaml"


class ContractSide(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    path: str
    schema_name: str | None = None
    table: str | None = None


class ContractOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    operation: str = Field(min_length=1)
    source: ContractSide
    target: ContractSide
    fields: dict[str, str] = Field(min_length=1)


class ContractMatrix(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1]
    operations: list[ContractOperation] = Field(min_length=1)


# === フィールドマッピング検証 ===


def check_field_mapping(
    source: dict[str, dict],
    target: dict[str, dict],
    mapping: dict[str, str],
) -> list[str]:
    """入出力または API⇔DB 間の項目欠落・重複・型/必須/NULL/既定値の不整合を検証する。"""
    problems: list[str] = []
    for key in sorted(source.keys() - mapping.keys()):
        problems.append(f"対応先未定義: {key}")
    for key, count in sorted(Counter(mapping.values()).items()):
        if count > 1:
            problems.append(f"対応先の重複: {key}")
    for key in sorted(target.keys() - set(mapping.values())):
        if target[key].get("required") and "default" not in target[key]:
            problems.append(f"必須項目の対応元未定義: {key}")
    for left, right in sorted(mapping.items()):
        if left not in source or right not in target:
            problems.append(f"存在しない項目: {left} -> {right}")
            continue
        for attr in ("type", "required", "nullable", "default"):
            s_val = source[left].get(attr, False if attr in {"required", "nullable"} else None)
            t_val = target[right].get(attr, False if attr in {"required", "nullable"} else None)
            differs = type(s_val) is not type(t_val) or s_val != t_val
            missing_def = attr == "default" and (attr in source[left]) != (attr in target[right])
            if differs or missing_def:
                problems.append(f"{left} -> {right} の {attr} が一致しません。")
    return problems


def _is_contract_path(rel_path: str, contracts_dir: str) -> bool:
    norm = normalize_rel_path(rel_path)
    name = Path(norm).name.lower()
    prefix = normalize_rel_path(contracts_dir).rstrip("/") + "/"
    return (
        norm.startswith((prefix, "db/migrations/"))
        or (name.startswith("openapi") and Path(name).suffix in {".yaml", ".yml", ".json"})
        or Path(name).suffix in {".sql", ".sqlite", ".sqlite3"}
    )


def _sqlite_fields(path: Path, table: str) -> dict[str, dict]:
    """SQLite データベースを読み取り専用で検査し、カラム型・NOT NULL・既定値を抽出する。"""
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        relation = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if relation is None:
            raise ValueError(f"SQLite テーブルが存在しません: {table}")
        result: dict[str, dict] = {}
        for _, name, sql_type, not_null, default, primary, hidden in conn.execute(
            "SELECT * FROM pragma_table_xinfo(?)", (table,)
        ):
            if hidden:
                raise ValueError(f"生成列/hidden 列は未対応です: {table}.{name}")
            kind = {
                "INTEGER": "integer",
                "INT": "integer",
                "REAL": "number",
                "NUMERIC": "number",
                "TEXT": "string",
                "BOOLEAN": "boolean",
            }.get(sql_type.upper())
            if kind is None:
                raise ValueError(f"SQLite 型を解決できません: {table}.{name} ({sql_type})")
            required = bool(not_null or (primary and sql_type.upper() == "INTEGER"))
            entry: dict[str, object] = {
                "type": kind,
                "required": required and default is None,
                "nullable": not required,
            }
            if default is not None:
                quoted = re.fullmatch(r"'((?:[^']|'')*)'", str(default))
                if quoted:
                    entry["default"] = quoted.group(1).replace("''", "'")
                else:
                    try:
                        entry["default"] = json.loads(str(default).lower())
                    except ValueError as exc:
                        raise ValueError(f"SQLite 既定値を比較できません: {table}.{name}") from exc
            result[name] = entry
        return result
    finally:
        conn.close()


def _json_schema_fields(schema: dict) -> dict[str, dict]:
    unresolved = {"$ref", "allOf", "oneOf", "anyOf", "if", "then", "else", "not", "patternProperties"}
    if schema.get("type") != "object" or (unresolved & set(schema.keys())):
        raise ValueError("明示的な object 型の契約スキーマを指定してください。")
    properties = schema.get("properties", {})
    required = set(schema.get("required", []))
    if not properties or (required - set(properties.keys())):
        raise ValueError("契約にフィールドがないか、未定義の必須フィールドがあります。")
    result: dict[str, dict] = {}
    for name, value in sorted(properties.items()):
        kind = value.get("type")
        nullable = value.get("nullable", False)
        if isinstance(kind, list) and len(kind) == 2 and "null" in kind:
            nullable = True
            kind = next(item for item in kind if item != "null")
        if not isinstance(kind, str) or kind not in {"integer", "number", "string", "boolean"}:
            raise ValueError(f"項目の型を比較できません: {name}")
        if (unresolved & set(value.keys())) or not isinstance(nullable, bool):
            raise ValueError(f"項目の制約を比較できません: {name}")
        entry: dict[str, object] = {"type": kind, "required": name in required, "nullable": nullable}
        if "default" in value:
            entry["default"] = value["default"]
        result[name] = entry
    return result


def _contract_fields(repo_root: Path, side: ContractSide, contracts_dir: str) -> dict[str, dict]:
    path = ensure_within_repo(repo_root, side.path, forbid_symlinks=True, must_exist=True)
    if not _is_contract_path(side.path, contracts_dir):
        raise ValueError(f"管理対象外の契約パスです: {side.path}")
    if side.table:
        if path.suffix.lower() not in {".sqlite", ".sqlite3"} or side.schema_name:
            raise ValueError(f"SQLite テーブル指定を確認してください: {side.path}")
        return _sqlite_fields(path, side.table)
    if path.suffix.lower() not in {".json", ".yaml", ".yml"}:
        raise ValueError(f"未対応の契約形式です: {side.path}")
    schema = yaml.safe_load(path.read_text(encoding="utf-8"))
    if side.schema_name:
        schema = schema["components"]["schemas"][side.schema_name]
    return _json_schema_fields(schema)


def run_contract_checks(repo_root: Path, changed_paths: list[str] | None = None) -> list[ContractFinding]:
    """契約ファイル・SQL移行・操作別データ連携マトリクスを検証する。"""
    profile = load_project_profile(repo_root)
    contracts_dir = normalize_rel_path(profile.paths.contracts_dir)
    changes = [normalize_rel_path(p) for p in (changed_paths or [])]

    # DB も API も利用せず契約ファイルも存在しないプロジェクトは適用対象外
    managed: set[str] = set()
    for base in (repo_root / contracts_dir, repo_root / "db"):
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    rel = path.relative_to(repo_root).as_posix()
                    if _is_contract_path(rel, contracts_dir):
                        managed.add(rel)
    for rel in changes:
        if _is_contract_path(rel, contracts_dir):
            managed.add(rel)

    if not managed:
        return [("データ契約", "NOT_APPLICABLE", "API・DB スキーマおよび契約ファイルが存在しないため適用対象外です。", [])]

    findings: list[ContractFinding] = []
    # 破壊的マイグレーション検出
    for rel in sorted(managed.intersection(changes)):
        if not rel.startswith("db/migrations/") and Path(rel).suffix.lower() != ".sql":
            continue
        target = repo_root / rel
        if not target.is_file():
            findings.append((rel, "BLOCKED", "マイグレーションファイルが削除されています。", []))
            continue
        text = target.read_text(encoding="utf-8", errors="replace")
        if re.search(r"\b(?:DROP\s+(?:TABLE|COLUMN)|TRUNCATE|DELETE\s+FROM)\b", text, re.I):
            findings.append((rel, "BLOCKED", "破壊的マイグレーション候補を検出しました。影響確認とDB結合テストが必要です。", [target]))

    matrix_rel = contract_matrix_rel(contracts_dir)
    matrix_path = repo_root / matrix_rel
    if not matrix_path.is_file():
        return findings + [("データ連携マトリクス", "BLOCKED", f"{matrix_rel} が存在しません。", [])]

    try:
        operations = ContractMatrix.model_validate(
            yaml.safe_load(matrix_path.read_text(encoding="utf-8"))
        ).operations
        if len({op.operation for op in operations}) != len(operations):
            raise ValueError("操作 ID が重複しています。")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return findings + [("データ連携マトリクス", "BLOCKED", f"マトリクス検証失敗: {exc}", [matrix_path])]

    for op in operations:
        evidence = [matrix_path]
        try:
            src_fields = _contract_fields(repo_root, op.source, contracts_dir)
            tgt_fields = _contract_fields(repo_root, op.target, contracts_dir)
        except Exception as exc:  # noqa: BLE001
            findings.append((op.operation, "BLOCKED", f"データ契約を解決できません: {exc}", evidence))
            continue
        evidence.extend([repo_root / op.source.path, repo_root / op.target.path])
        violations = check_field_mapping(src_fields, tgt_fields, op.fields)
        findings.append(
            (
                op.operation,
                "FAIL" if violations else "PASS",
                " / ".join(violations) if violations else "項目契約が一致しています。",
                evidence,
            )
        )
    return findings
