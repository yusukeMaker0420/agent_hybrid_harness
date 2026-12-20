"""正式仕様書（画面仕様・チェック仕様）整合性検証モジュール。

@file src/harness/validation/spec_validator.py
@description YAML frontmatter、仕様ID/チェックID/データID/API ID/外部連携IDの一意性、
    `path:line` 根拠の実在確認、OpenSpec WHEN/THEN シナリオ、判断表・Mermaidフローチャートと
    チェック仕様一覧の整合性、OpenAPI 契約エンドポイント照合、相対リンク切れ、
    および正式仕様ディレクトリへのサンプル混入を機械的に検証する。

Why:
    参照元の spec_validator を汎用化し、画面を持たない CLI / ライブラリ / API サーバーでは
    画面仕様書を必須としない一方、宣言された参照・ID・リンクの破綻は漏れなく検出するため。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from harness.core.config import load_project_profile
from harness.core.models import (
    ProjectProfile,
    SpecCheckReport,
    SpecFrontmatter,
    SpecValidationIssue,
)
from harness.core.paths import ensure_within_repo, normalize_rel_path

REQUIREMENT_RE = re.compile(r"^###\s+Requirement:\s+", re.MULTILINE)
SCENARIO_RE = re.compile(r"^####\s+Scenario:\s+", re.MULTILINE)
WHEN_RE = re.compile(r"\*\*WHEN\*\*")
THEN_RE = re.compile(r"\*\*THEN\*\*")
CHECK_ID_RE = re.compile(r"\b(CHK-(?:[A-Z0-9]+-)*\d+)\b")
DATA_ID_RE = re.compile(r"\b(DATA-(?:[A-Z0-9]+-)*\d+)\b")
API_ID_RE = re.compile(r"\b(API-(?:[A-Z0-9]+-)*\d+)\b")
EXT_ID_RE = re.compile(r"\b(EXT-(?:[A-Z0-9]+-)*\d+)\b")
SPEC_ID_RE = re.compile(r"\b(SPEC-(?:[A-Z0-9]+-)*\d+)\b")
SCREEN_ID_RE = re.compile(r"\b(SCR-\d+)\b")
MD_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
MERMAID_BLOCK_RE = re.compile(r"```mermaid\s*(.*?)```", re.DOTALL)


@dataclass
class ParsedSpecDocument:
    """解析済みの機能・チェック仕様ドキュメント表現。"""

    path: Path
    rel_path: str
    frontmatter: SpecFrontmatter | None
    body: str
    unknown_count: int
    requirement_names: list[str]
    scenario_names: list[str]
    check_ids: list[str] = field(default_factory=list)
    check_test_refs: dict[str, list[str]] = field(default_factory=dict)
    data_ids: list[str] = field(default_factory=list)
    api_ids: list[str] = field(default_factory=list)
    ext_ids: list[str] = field(default_factory=list)


# === Markdown セクション・テーブル解析 ===


def split_frontmatter(text: str) -> tuple[dict[str, object] | None, str, str | None]:
    """Markdown 先頭の YAML frontmatter と本文を分離する。"""
    if not text.startswith("---"):
        return None, text, "YAML frontmatter が先頭に存在しません。"
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None, text, "YAML frontmatter の閉じ記号 `---` がありません。"
    try:
        loaded = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError as exc:
        return None, parts[2], f"YAML 解析エラー: {exc}"
    if not isinstance(loaded, dict):
        return None, parts[2], "YAML frontmatter はマッピング形式である必要があります。"
    return loaded, parts[2].lstrip("\r\n"), None


def _extract_section_body(body: str, heading_keywords: tuple[str, ...]) -> str:
    lines = body.splitlines()
    capturing = False
    collected: list[str] = []
    for line in lines:
        if line.startswith("## "):
            if capturing:
                break
            heading = line[3:].strip()
            if any(kw in heading for kw in heading_keywords):
                capturing = True
                continue
        elif capturing:
            collected.append(line)
    return "\n".join(collected)


def _parse_markdown_table_rows(section_body: str) -> list[dict[str, str]]:
    """セクション内の全 Markdown テーブルをテーブル境界ごとにヘッダー分離して解析する。"""
    headers: list[str] | None = None
    rows: list[dict[str, str]] = []
    for line in section_body.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            # 空行・見出し・地の文を挟んだら次のテーブル用にヘッダーをリセットする
            headers = None
            continue
        cells = [
            c.replace("\\|", "|").strip().strip("`")
            for c in re.split(r"(?<!\\)\|", stripped.strip("|"))
        ]
        if not cells:
            continue
        if headers is None:
            headers = cells
            continue
        if all(set(c) <= {"-", ":"} for c in cells if c):
            continue
        rows.append({headers[i]: cells[i] if i < len(cells) else "" for i in range(len(headers))})
    return rows


def extract_check_spec_metadata(
    body: str,
) -> tuple[list[str], dict[str, list[str]], list[str], list[str], list[str]]:
    """チェック仕様一覧・判断表・Mermaid フローチャートから CHK-XXX とテスト参照を抽出する。"""
    check_section = _extract_section_body(body, ("チェック仕様一覧", "Check Specifications"))
    decision_section = _extract_section_body(body, ("判断表", "Decision Table"))

    defined_ids: list[str] = []
    duplicate_ids: list[str] = []
    check_test_refs: dict[str, list[str]] = {}
    seen: set[str] = set()

    if check_section:
        test_col_idx: int | None = None
        for line in check_section.splitlines():
            stripped = line.strip()
            if not stripped.startswith("|"):
                continue
            cells = [
                c.replace("\\|", "|").strip().strip("`")
                for c in re.split(r"(?<!\\)\|", stripped.strip("|"))
            ]
            if not cells:
                continue
            if "チェックID" in cells[0] or "Check ID" in cells[0]:
                for idx, header in enumerate(cells):
                    if "関連テスト" in header or "テストID" in header or "Test" in header:
                        test_col_idx = idx
                        break
                continue
            if all(set(c) <= {"-", ":"} for c in cells if c):
                continue
            match = CHECK_ID_RE.search(cells[0])
            if not match:
                continue
            cid = match.group(1)
            if cid in seen:
                if cid not in duplicate_ids:
                    duplicate_ids.append(cid)
            else:
                seen.add(cid)
                defined_ids.append(cid)
            refs: list[str] = []
            if test_col_idx is not None and test_col_idx < len(cells):
                raw_ref = cells[test_col_idx]
                if raw_ref and raw_ref not in {"-", "―", "なし", "未設定", "N/A"}:
                    for part in re.split(r"[,、\s]+", raw_ref):
                        cleaned = part.strip().strip("`")
                        if cleaned and cleaned not in {"-", "―", "なし", "N/A"}:
                            refs.append(cleaned)
            check_test_refs[cid] = refs

    decision_refs = sorted(set(CHECK_ID_RE.findall(decision_section))) if decision_section else []
    mermaid_blocks = "\n".join(MERMAID_BLOCK_RE.findall(body))
    mermaid_refs = sorted(set(CHECK_ID_RE.findall(mermaid_blocks))) if mermaid_blocks else []
    return defined_ids, check_test_refs, duplicate_ids, decision_refs, mermaid_refs


def _extract_extended_spec_metadata(
    body: str,
) -> tuple[list[str], list[str], list[str], list[str], list[tuple[str, str]]]:
    data_section = _extract_section_body(body, ("データ仕様", "データ項目", "Data Specification"))
    api_section = _extract_section_body(body, ("API仕様", "API Specification"))
    ext_section = _extract_section_body(body, ("外部連携", "External Integration"))

    data_ids: list[str] = []
    duplicate_physical: list[str] = []
    seen_physical: set[str] = set()
    if data_section:
        for row in _parse_markdown_table_rows(data_section):
            raw_id = row.get("データID", "") or row.get("Data ID", "")
            m = DATA_ID_RE.search(raw_id)
            if m and m.group(1) not in data_ids:
                data_ids.append(m.group(1))
            phys = (row.get("物理名", "") or row.get("Physical Name", "")).strip()
            if phys and phys not in {"-", "―", "該当なし", "N/A"}:
                if phys in seen_physical and phys not in duplicate_physical:
                    duplicate_physical.append(phys)
                seen_physical.add(phys)

    api_ids: list[str] = []
    api_endpoints: list[tuple[str, str]] = []
    if api_section:
        for row in _parse_markdown_table_rows(api_section):
            raw_id = row.get("API ID", "")
            m = API_ID_RE.search(raw_id)
            if m and m.group(1) not in api_ids:
                api_ids.append(m.group(1))
            endpoint = (row.get("エンドポイント", "") or row.get("Endpoint", "")).strip()
            method = (row.get("メソッド", "") or row.get("Method", "")).strip().upper()
            purpose = row.get("APIの目的・業務上の役割", "") + row.get("APIの目的", "") + row.get("Purpose", "")
            if (
                endpoint
                and endpoint not in {"-", "―", "該当なし", "N/A"}
                and method
                and method not in {"-", "―", "該当なし", "N/A"}
                and "該当なし" not in purpose
            ):
                api_endpoints.append((method, endpoint))

    ext_ids: list[str] = []
    if ext_section:
        for row in _parse_markdown_table_rows(ext_section):
            raw_id = row.get("連携ID", "") or row.get("Integration ID", "")
            m = EXT_ID_RE.search(raw_id)
            if m and m.group(1) not in ext_ids:
                ext_ids.append(m.group(1))

    return data_ids, api_ids, ext_ids, duplicate_physical, api_endpoints


# === 個別検証ヘルパー ===


def validate_evidence_reference(repo_root: Path, ref: str) -> str | None:
    """Resolve one citation without loading the entire referenced file."""
    filename, _, number = ref.strip().rpartition(":")
    if not filename or ":" in filename or not number.isdecimal():
        return f"path:line の形式で根拠を指定してください ({ref})"
    try:
        row = int(number)
        source = ensure_within_repo(repo_root, filename, must_exist=True)
        if row > 0:
            with source.open(encoding="utf-8", errors="replace") as lines:
                for index, _line in enumerate(lines, start=1):
                    if index == row:
                        return None
                # Existing specifications can cite an empty file at its first line.
                if row == 1:
                    return None
    except (ValueError, OSError) as error:
        return f"{ref} を参照できません ({error})"
    return f"指定行が範囲外です ({ref})"


def _uncertainties(body: str) -> int:
    return sum(body.count(marker) for marker in ("未確定", "要確認")) + sum(
        1 for _ in re.finditer(r"(?<!\w)UNKNOWN(?!\w)", body)
    )


def _audit_sources(
    root: Path, spec: SpecFrontmatter, filename: str, required: bool, unresolved: int,
) -> list[SpecValidationIssue]:
    findings: list[SpecValidationIssue] = []
    if required:
        for citation in spec.evidence:
            problem = validate_evidence_reference(root, citation)
            if problem:
                findings.append(SpecValidationIssue(
                    file_path=filename, severity="error", code="BROKEN_EVIDENCE", message=problem
                ))
        if not spec.evidence:
            findings.append(SpecValidationIssue(
                file_path=filename, severity="error", code="MISSING_EVIDENCE",
                message="evidence に少なくとも1件の根拠を指定してください。",
            ))
    if unresolved and spec.status == "approved":
        findings.append(SpecValidationIssue(
            file_path=filename, severity="warning", code="APPROVED_WITH_UNKNOWN",
            message=f"承認済みの {spec.spec_id} に未解決の記述が {unresolved} 件残っています。",
        ))
    return findings


def _validate_api_contracts(
    repo_root: Path,
    rel_path: str,
    api_contracts: list[str],
    api_endpoints: list[tuple[str, str]],
) -> list[SpecValidationIssue]:
    issues: list[SpecValidationIssue] = []
    loaded_paths: dict[str, set[str]] = {}
    for contract_rel in api_contracts:
        try:
            target = ensure_within_repo(repo_root, contract_rel, forbid_symlinks=True)
        except ValueError as exc:
            issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="BROKEN_API_CONTRACT", message=str(exc)))
            continue
        if not target.is_file():
            issues.append(
                SpecValidationIssue(
                    file_path=rel_path,
                    severity="error",
                    code="BROKEN_API_CONTRACT",
                    message=f"API契約ファイルが存在しません: {contract_rel}",
                )
            )
            continue
        try:
            raw_text = target.read_text(encoding="utf-8", errors="replace")
            data = json.loads(raw_text) if target.suffix.lower() == ".json" else yaml.safe_load(raw_text)
        except Exception as exc:  # noqa: BLE001
            issues.append(
                SpecValidationIssue(
                    file_path=rel_path,
                    severity="error",
                    code="BROKEN_API_CONTRACT",
                    message=f"API契約ファイルの解析に失敗しました ({contract_rel}): {exc}",
                )
            )
            continue
        if isinstance(data, dict) and isinstance(data.get("paths"), dict):
            for ep, methods_map in data["paths"].items():
                if isinstance(methods_map, dict):
                    loaded_paths.setdefault(str(ep), set()).update(str(m).upper() for m in methods_map)

    if loaded_paths and api_endpoints:
        for method, endpoint in api_endpoints:
            if endpoint not in loaded_paths or method not in loaded_paths[endpoint]:
                issues.append(
                    SpecValidationIssue(
                        file_path=rel_path,
                        severity="error",
                        code="API_CONTRACT_MISMATCH",
                        message=f"API仕様 '{method} {endpoint}' が参照先 OpenAPI 契約に存在しません。",
                    )
                )
    return issues


def _validate_relative_links(repo_root: Path, doc_path: Path, rel_path: str, body: str) -> list[SpecValidationIssue]:
    issues: list[SpecValidationIssue] = []
    stripped_body = re.sub(r"```.*?```", "", body, flags=re.DOTALL)
    for match in MD_LINK_RE.finditer(stripped_body):
        raw_target = match.group(1).strip().split("#", 1)[0].split("?", 1)[0]
        if not raw_target or raw_target.startswith(("http://", "https://", "mailto:", "file://")):
            continue
        resolved = (doc_path.parent / raw_target).resolve()
        if not resolved.is_relative_to(repo_root.resolve()):
            continue
        if not resolved.exists():
            issues.append(
                SpecValidationIssue(
                    file_path=rel_path,
                    severity="error",
                    code="BROKEN_DOC_LINK",
                    message=f"リンク先ファイルが存在しません: {raw_target}",
                )
            )
    return issues


def run_openspec_cli_validate(repo_root: Path) -> tuple[str, str]:
    """プロジェクトローカルまたは PATH 上の OpenSpec CLI で検証を実行する。"""
    local_bin = repo_root / "node_modules" / ".bin" / ("openspec.cmd" if os.name == "nt" else "openspec")
    exe = str(local_bin) if local_bin.is_file() else shutil.which("openspec")
    if not exe:
        return "not_installed", "OpenSpec CLI が見つかりません（任意依存）。"

    env = os.environ.copy()
    env["OPENSPEC_TELEMETRY"] = "0"
    proc = subprocess.run(
        [exe, "validate", "--all", "--strict", "--json"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        shell=False,
    )
    combined = (proc.stdout or proc.stderr or "").strip()
    return ("passed" if proc.returncode == 0 else "failed"), combined


# === 単一・全仕様検証 ===


def parse_and_validate_spec_file(
    repo_root: Path,
    spec_path: Path,
    *,
    profile: ProjectProfile,
    forbid_sample: bool = True,
) -> tuple[ParsedSpecDocument, list[SpecValidationIssue]]:
    """単一の機能・チェック仕様ファイルを解析・検証する。"""
    rel_path = spec_path.relative_to(repo_root).as_posix()
    text = spec_path.read_text(encoding="utf-8", errors="replace")
    raw_fm, body, fm_err = split_frontmatter(text)
    issues: list[SpecValidationIssue] = []

    req_names = [line.replace("### Requirement:", "").strip() for line in body.splitlines() if line.startswith("### Requirement:")]
    scen_names = [line.replace("#### Scenario:", "").strip() for line in body.splitlines() if line.startswith("#### Scenario:")]
    unknown_count = _uncertainties(body)

    if fm_err or raw_fm is None:
        issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="INVALID_FRONTMATTER", message=fm_err or "frontmatter 不正"))
        return ParsedSpecDocument(spec_path, rel_path, None, body, unknown_count, req_names, scen_names), issues

    try:
        fm = SpecFrontmatter.model_validate(raw_fm)
    except Exception as exc:  # noqa: BLE001
        issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="SCHEMA_VALIDATION_FAILED", message=f"frontmatter スキーマ違反: {exc}"))
        return ParsedSpecDocument(spec_path, rel_path, None, body, unknown_count, req_names, scen_names), issues

    if forbid_sample and (fm.is_sample or "SAMPLE" in fm.spec_id.upper() or "[SAMPLE]" in fm.title):
        issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="SAMPLE_IN_OFFICIAL_SPECS", message="正式仕様ディレクトリにサンプル仕様が混入しています。"))

    issues.extend(_audit_sources(
        repo_root, fm, rel_path, profile.gates.fail_on_missing_evidence_citation, unknown_count
    ))

    if not REQUIREMENT_RE.search(body):
        issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="MISSING_REQUIREMENT", message="`### Requirement:` 見出しがありません。"))
    if not SCENARIO_RE.search(body) or not WHEN_RE.search(body) or not THEN_RE.search(body):
        issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="MISSING_SCENARIO_WHEN_THEN", message="`#### Scenario:` および `**WHEN**` / `**THEN**` 記述が不足しています。"))

    if fm.last_modified_by and fm.last_modified_by.strip().lower() in {"developer-name", "example"}:
        issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="PLACEHOLDER_ATTRIBUTION", message="last_modified_by にプレースホルダ値が残っています。"))

    check_ids, check_test_refs, dup_checks, decision_refs, mermaid_refs = extract_check_spec_metadata(body)
    for dup_cid in dup_checks:
        issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="DUPLICATE_CHECK_ID", message=f"チェックID '{dup_cid}' が重複しています。"))
    defined_set = set(check_ids)
    if defined_set or decision_refs or mermaid_refs:
        for d_ref in decision_refs:
            if d_ref not in defined_set:
                issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="UNKNOWN_CHECK_REF_IN_DECISION_TABLE", message=f"判断表が存在しないチェックID '{d_ref}' を参照しています。"))
        for m_ref in mermaid_refs:
            if m_ref not in defined_set:
                issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="UNKNOWN_CHECK_REF_IN_FLOWCHART", message=f"Mermaidフローチャートが存在しないチェックID '{m_ref}' を参照しています。"))

    data_ids, api_ids, ext_ids, dup_phys, api_endpoints = _extract_extended_spec_metadata(body)
    for phys in dup_phys:
        issues.append(SpecValidationIssue(file_path=rel_path, severity="error", code="DUPLICATE_DATA_FIELD", message=f"データ項目一覧内で物理名 '{phys}' が重複しています。"))
    if fm.api_contracts:
        issues.extend(_validate_api_contracts(repo_root, rel_path, fm.api_contracts, api_endpoints))

    screens_root = repo_root / normalize_rel_path(profile.paths.screens_dir)
    if not fm.is_sample and fm.screens:
        for scr in fm.screens:
            scr_file = screens_root / f"{scr.strip().lower()}.md"
            if not scr_file.is_file():
                issues.append(
                    SpecValidationIssue(
                        file_path=rel_path,
                        severity="error",
                        code="BROKEN_SCREEN_REF",
                        message=f"参照された画面仕様書が存在しません: {profile.paths.screens_dir}/{scr.strip().lower()}.md",
                    )
                )

    issues.extend(_validate_relative_links(repo_root, spec_path, rel_path, body))

    doc = ParsedSpecDocument(
        path=spec_path,
        rel_path=rel_path,
        frontmatter=fm,
        body=body,
        unknown_count=unknown_count,
        requirement_names=req_names,
        scenario_names=scen_names,
        check_ids=check_ids,
        check_test_refs=check_test_refs,
        data_ids=data_ids,
        api_ids=api_ids,
        ext_ids=ext_ids,
    )
    return doc, issues


def validate_project_references(
    repo_root: Path,
    documents: list[ParsedSpecDocument],
    profile: ProjectProfile,
) -> list[SpecValidationIssue]:
    """仕様間・画面仕様間の ID 参照切れおよび削除済み仕様参照を検査する。"""
    issues: list[SpecValidationIssue] = []
    specs = {doc.frontmatter.spec_id: doc for doc in documents if doc.frontmatter}
    screens: dict[str, Path] = {}
    screens_dir = repo_root / normalize_rel_path(profile.paths.screens_dir)

    if screens_dir.is_dir():
        for path in sorted(screens_dir.glob("scr-*.md")):
            rel = path.relative_to(repo_root).as_posix()
            body = path.read_text(encoding="utf-8", errors="replace")
            match = SCREEN_ID_RE.search(body)
            if not match:
                issues.append(SpecValidationIssue(file_path=rel, severity="error", code="MISSING_SCREEN_ID", message="画面ID (SCR-XXX) が見つかりません。"))
                continue
            sid = match.group(1)
            if sid in screens or path.stem.upper() != sid:
                issues.append(SpecValidationIssue(file_path=rel, severity="error", code="DUPLICATE_SCREEN_ID", message=f"画面ID '{sid}' が重複またはファイル名と不一致です。"))
            screens[sid] = path
            issues.extend(_validate_relative_links(repo_root, path, rel, body))

    known_buckets = [
        (SPEC_ID_RE, set(specs), "BROKEN_SPEC_REF"),
        (CHECK_ID_RE, {c for d in documents for c in d.check_ids}, "BROKEN_CHECK_REF"),
        (DATA_ID_RE, {x for d in documents for x in d.data_ids}, "BROKEN_DATA_REF"),
        (API_ID_RE, {x for d in documents for x in d.api_ids}, "BROKEN_API_REF"),
        (EXT_ID_RE, {x for d in documents for x in d.ext_ids}, "BROKEN_EXT_REF"),
    ]
    for doc in documents:
        if not doc.frontmatter:
            continue
        for rel_sid in doc.frontmatter.related_specs:
            if rel_sid not in specs:
                issues.append(
                    SpecValidationIssue(
                        file_path=doc.rel_path,
                        severity="error",
                        code="BROKEN_RELATED_SPEC",
                        message=f"related_specs に指定された仕様ID '{rel_sid}' が存在しません。",
                    )
                )
        for pattern, known_ids, code in known_buckets:
            # 宣言が1件もないID体系は無関係プロジェクトで誤爆しないようチェックしない
            if not known_ids and code != "BROKEN_SPEC_REF":
                continue
            for missing in sorted(set(pattern.findall(doc.body)) - known_ids):
                issues.append(
                    SpecValidationIssue(
                        file_path=doc.rel_path,
                        severity="error",
                        code=code,
                        message=f"存在しないID '{missing}' を本文中で参照しています。",
                    )
                )
    return issues


def check_specs(
    repo_root: Path,
    *,
    extra_paths: list[Path] | None = None,
    forbid_sample_in_official: bool = True,
    run_openspec_cli: bool | None = None,
) -> tuple[SpecCheckReport, list[ParsedSpecDocument]]:
    """プロジェクトの全正式仕様を検証する。"""
    profile = load_project_profile(repo_root)
    specs_dir = repo_root / normalize_rel_path(profile.paths.specs_dir)
    official_files = sorted(specs_dir.rglob("*.md")) if specs_dir.is_dir() else []

    targets: list[tuple[Path, bool]] = [(p, forbid_sample_in_official) for p in official_files]
    for path in extra_paths or []:
        targets.append((path, False))

    parsed_docs: list[ParsedSpecDocument] = []
    all_issues: list[SpecValidationIssue] = []

    seen_maps: dict[str, dict[str, str]] = {
        "SPEC": {},
        "CHK": {},
        "DATA": {},
        "API": {},
        "EXT": {},
    }

    for path, forbid_sample in targets:
        doc, issues = parse_and_validate_spec_file(
            repo_root, path, profile=profile, forbid_sample=forbid_sample
        )
        parsed_docs.append(doc)
        all_issues.extend(issues)
        if doc.frontmatter:
            sid = doc.frontmatter.spec_id
            if sid in seen_maps["SPEC"]:
                all_issues.append(
                    SpecValidationIssue(
                        file_path=doc.rel_path,
                        severity="error",
                        code="DUPLICATE_SPEC_ID",
                        message=f"仕様ID '{sid}' が {seen_maps['SPEC'][sid]} と重複しています。",
                    )
                )
            else:
                seen_maps["SPEC"][sid] = doc.rel_path

        for bucket_name, ids_list, code in (
            ("CHK", doc.check_ids, "DUPLICATE_CHECK_ID"),
            ("DATA", doc.data_ids, "DUPLICATE_DATA_ID"),
            ("API", doc.api_ids, "DUPLICATE_API_ID"),
            ("EXT", doc.ext_ids, "DUPLICATE_EXT_ID"),
        ):
            for item_id in ids_list:
                prev = seen_maps[bucket_name].get(item_id)
                if prev and prev != doc.rel_path:
                    all_issues.append(
                        SpecValidationIssue(
                            file_path=doc.rel_path,
                            severity="error",
                            code=code,
                            message=f"{bucket_name} ID '{item_id}' が {prev} と重複しています。",
                        )
                    )
                else:
                    seen_maps[bucket_name][item_id] = doc.rel_path

    all_issues.extend(validate_project_references(repo_root, parsed_docs, profile))

    should_run_cli = (
        run_openspec_cli
        if run_openspec_cli is not None
        else (profile.external_oss.openspec and profile.gates.require_openspec_cli)
    )
    if should_run_cli:
        cli_status, cli_msg = run_openspec_cli_validate(repo_root)
        if cli_status == "not_installed" and profile.gates.require_openspec_cli:
            cli_status = "failed"
    else:
        cli_status, cli_msg = "skipped", "skipped by policy"

    valid_count = sum(
        1
        for doc in parsed_docs
        if doc.frontmatter is not None
        and not any(i.file_path == doc.rel_path and i.severity == "error" for i in all_issues)
    )
    report = SpecCheckReport(
        checked_files=len(targets),
        valid_specs=valid_count,
        unknown_count=sum(d.unknown_count for d in parsed_docs),
        openspec_cli_status=cli_status,  # type: ignore[arg-type]
        openspec_cli_message=cli_msg,
        issues=all_issues,
    )
    return report, parsed_docs
