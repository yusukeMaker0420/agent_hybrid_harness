"""多言語対応 仕様⇔テスト トレーサビリティ集計・テスト品質監査モジュール。

@file src/harness/validation/traceability.py
@description Python / JavaScript / TypeScript / Go / C# のテストファイルを走査して
    空テスト・アサーション欠如・skip/ignore を検出し、JUnit XML / NUnit XML / JSON の
    最新テスト実行結果と正式仕様（SPEC-XXX および CHK-XXX）を突き合わせる。

Why:
    要件19「テストが一件関連付けられているだけで、仕様全体が検証されていると判断しないこと」
    および要件29「未実行・0件・結果欠損を合格扱いしないこと」を言語非依存で強制するため。
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from harness.approval.guard import ASSERT_LINE_PATTERNS, TEST_SKIP_PATTERNS
from harness.core.config import load_project_profile
from harness.core.paths import normalize_rel_path
from harness.validation.spec_validator import check_specs

JS_TEST_BLOCK_RE = re.compile(r"""\b(?:it|test)\s*\(\s*["'`]([^"'`]+)["'`]\s*,\s*(?:async\s*)?(?:\([^)]*\)\s*=>|function\s*\([^)]*\))\s*\{""")
GO_TEST_FUNC_RE = re.compile(r"\bfunc\s+(Test[A-Za-z0-9_]+)\s*\([^)]*\)\s*\{")
CS_TEST_ATTR_RE = re.compile(r"(?:\[|\,\s*)(?:Test|UnityTest)\b")
CS_TEST_METHOD_RE = re.compile(
    r"((?:\[[^\]]+\]\s*)*)(?:public|private|internal)\s+(?:IEnumerator|void|async\s+Task)\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^)]*\)\s*\{",
    re.MULTILINE,
)
CHK_TAG_RE = re.compile(r"\b(CHK-(?:[A-Z0-9]+-)*\d+)\b")


@dataclass
class TestMetadataEntry:
    """テストコードから抽出した説明・関連チェックID。"""

    test_key: str
    file_path: str
    purpose: str = ""
    check_ids: list[str] = field(default_factory=list)


@dataclass
class TestAuditIssue:
    """テスト品質監査で検出された問題。"""

    file_path: str
    test_name: str
    code: str
    message: str


@dataclass
class SpecTraceEntry:
    """仕様1件に対するテスト紐付け・実行状態。"""

    spec_id: str
    title: str
    status: str
    declared_tests: list[str]
    matched_results: dict[str, str]
    verification_status: str  # VERIFIED | UNVERIFIED | FAILED
    declared_checks: list[str] = field(default_factory=list)
    unverified_checks: list[str] = field(default_factory=list)


@dataclass
class TraceabilityReport:
    """トレーサビリティおよびテスト品質監査結果。"""

    spec_entries: list[SpecTraceEntry] = field(default_factory=list)
    test_audit_issues: list[TestAuditIssue] = field(default_factory=list)
    discovered_tests: list[str] = field(default_factory=list)
    executed_test_results: dict[str, str] = field(default_factory=dict)
    test_metadata: dict[str, TestMetadataEntry] = field(default_factory=dict)

    @property
    def unverified_count(self) -> int:
        return sum(1 for e in self.spec_entries if e.verification_status != "VERIFIED")

    @property
    def unverified_checks_count(self) -> int:
        return sum(len(e.unverified_checks) for e in self.spec_entries)

    def to_dict(self) -> dict[str, object]:
        return {
            "total_specs": len(self.spec_entries),
            "unverified_or_failed_specs": self.unverified_count,
            "unverified_checks_count": self.unverified_checks_count,
            "discovered_tests_count": len(self.discovered_tests),
            "executed_tests_count": len(self.executed_test_results),
            "test_audit_issues_count": len(self.test_audit_issues),
            "spec_entries": [
                {
                    "spec_id": e.spec_id,
                    "title": e.title,
                    "status": e.status,
                    "declared_tests": e.declared_tests,
                    "matched_results": e.matched_results,
                    "verification_status": e.verification_status,
                    "declared_checks": e.declared_checks,
                    "unverified_checks": e.unverified_checks,
                }
                for e in self.spec_entries
            ],
            "test_audit_issues": [
                {
                    "file_path": i.file_path,
                    "test_name": i.test_name,
                    "code": i.code,
                    "message": i.message,
                }
                for i in self.test_audit_issues
            ],
        }


# === 多言語テストコード監査 ===


def _extract_brace_body(text: str, open_idx: int) -> str:
    depth = 0
    for pos in range(open_idx, len(text)):
        if text[pos] == "{":
            depth += 1
        elif text[pos] == "}":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : pos]
    return text[open_idx + 1 :]


def _has_assertion_text(body: str) -> bool:
    return any(
        pat.search(line)
        for line in body.splitlines()
        for pat in ASSERT_LINE_PATTERNS
    )


def _audit_python_file(rel_path: str, text: str) -> tuple[list[str], list[TestAuditIssue], dict[str, TestMetadataEntry]]:
    discovered: list[str] = []
    issues: list[TestAuditIssue] = []
    meta: dict[str, TestMetadataEntry] = {}
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        issues.append(TestAuditIssue(rel_path, "<syntax>", "SYNTAX_ERROR", f"Python テスト構文エラー: {exc}"))
        return discovered, issues, meta

    lines = text.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            key = f"{Path(rel_path).stem}::{node.name}"
            discovered.append(key)
            doc = ast.get_docstring(node) or ""
            segment = "\n".join(lines[node.lineno - 1 : (node.end_lineno or node.lineno)])
            cids = sorted(set(CHK_TAG_RE.findall(doc + "\n" + segment)))
            meta[key] = TestMetadataEntry(test_key=key, file_path=rel_path, purpose=doc.splitlines()[0] if doc else "", check_ids=cids)

            # デコレータと本体内の skip 検出
            dec_start = min([d.lineno for d in node.decorator_list], default=node.lineno)
            full_seg = "\n".join(lines[dec_start - 1 : (node.end_lineno or node.lineno)])
            if any(pat.search(full_seg) for pat in TEST_SKIP_PATTERNS):
                issues.append(TestAuditIssue(rel_path, node.name, "SKIPPED_TEST", f"テスト '{node.name}' に skip/xfail が含まれます。"))

            # 空テスト（pass / docstring のみ）検出
            non_doc_body = [
                stmt for stmt in node.body
                if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str))
            ]
            if not non_doc_body or all(isinstance(s, ast.Pass) for s in non_doc_body):
                issues.append(TestAuditIssue(rel_path, node.name, "EMPTY_TEST", f"テスト '{node.name}' の本体が空です。"))
            else:
                has_assert = any(isinstance(sub, ast.Assert) for sub in ast.walk(node)) or _has_assertion_text(segment) or "pytest.raises" in segment
                if not has_assert:
                    issues.append(TestAuditIssue(rel_path, node.name, "NO_ASSERTION", f"テスト '{node.name}' にアサーションまたは例外検証がありません。"))
    return discovered, issues, meta


def _audit_js_ts_file(rel_path: str, text: str) -> tuple[list[str], list[TestAuditIssue], dict[str, TestMetadataEntry]]:
    discovered: list[str] = []
    issues: list[TestAuditIssue] = []
    meta: dict[str, TestMetadataEntry] = {}

    for line in text.splitlines():
        if any(pat.search(line) for pat in TEST_SKIP_PATTERNS):
            issues.append(TestAuditIssue(rel_path, "<skipped>", "SKIPPED_TEST", f"無効化されたテストがあります: {line.strip()}"))

    for match in JS_TEST_BLOCK_RE.finditer(text):
        test_name = match.group(1)
        key = f"{Path(rel_path).stem}::{test_name}"
        discovered.append(key)
        body = _extract_brace_body(text, match.end() - 1)
        cids = sorted(set(CHK_TAG_RE.findall(test_name + "\n" + body)))
        meta[key] = TestMetadataEntry(test_key=key, file_path=rel_path, purpose=test_name, check_ids=cids)
        if not body.strip():
            issues.append(TestAuditIssue(rel_path, test_name, "EMPTY_TEST", f"テスト '{test_name}' の本体が空です。"))
        elif not _has_assertion_text(body) and "assert.rejects" not in body and "assert.throws" not in body:
            issues.append(TestAuditIssue(rel_path, test_name, "NO_ASSERTION", f"テスト '{test_name}' にアサーションがありません。"))
    return discovered, issues, meta


def _audit_go_file(rel_path: str, text: str) -> tuple[list[str], list[TestAuditIssue], dict[str, TestMetadataEntry]]:
    discovered: list[str] = []
    issues: list[TestAuditIssue] = []
    meta: dict[str, TestMetadataEntry] = {}
    for match in GO_TEST_FUNC_RE.finditer(text):
        name = match.group(1)
        key = f"{Path(rel_path).stem}.{name}"
        discovered.append(key)
        body = _extract_brace_body(text, match.end() - 1)
        cids = sorted(set(CHK_TAG_RE.findall(body)))
        meta[key] = TestMetadataEntry(test_key=key, file_path=rel_path, purpose=name, check_ids=cids)
        if any(pat.search(body) for pat in TEST_SKIP_PATTERNS):
            issues.append(TestAuditIssue(rel_path, name, "SKIPPED_TEST", f"テスト '{name}' に t.Skip が含まれます。"))
        if not body.strip():
            issues.append(TestAuditIssue(rel_path, name, "EMPTY_TEST", f"テスト '{name}' の本体が空です。"))
        elif not _has_assertion_text(body):
            issues.append(TestAuditIssue(rel_path, name, "NO_ASSERTION", f"テスト '{name}' に失敗検証（t.Error/t.Fatal/assert）がありません。"))
    return discovered, issues, meta


def _audit_csharp_file(rel_path: str, text: str) -> tuple[list[str], list[TestAuditIssue], dict[str, TestMetadataEntry]]:
    discovered: list[str] = []
    issues: list[TestAuditIssue] = []
    meta: dict[str, TestMetadataEntry] = {}
    for match in CS_TEST_METHOD_RE.finditer(text):
        attrs, name = match.group(1), match.group(2)
        if not CS_TEST_ATTR_RE.search(attrs):
            continue
        key = f"{Path(rel_path).stem}.{name}"
        discovered.append(key)
        body = _extract_brace_body(text, match.end() - 1)
        cids = sorted(set(CHK_TAG_RE.findall(attrs + "\n" + body)))
        meta[key] = TestMetadataEntry(test_key=key, file_path=rel_path, purpose=name, check_ids=cids)
        if any(pat.search(attrs) for pat in TEST_SKIP_PATTERNS):
            issues.append(TestAuditIssue(rel_path, name, "SKIPPED_TEST", f"テスト '{name}' に [Ignore] 属性が付いています。"))
        if not body.strip():
            issues.append(TestAuditIssue(rel_path, name, "EMPTY_TEST", f"テスト '{name}' の本体が空です。"))
        elif not _has_assertion_text(body):
            issues.append(TestAuditIssue(rel_path, name, "NO_ASSERTION", f"テスト '{name}' に Assert 呼び出しがありません。"))
    return discovered, issues, meta


def audit_project_tests(repo_root: Path) -> tuple[list[str], list[TestAuditIssue], dict[str, TestMetadataEntry]]:
    """プロファイルの test_roots 配下のテストファイルを言語別に品質監査する。"""
    profile = load_project_profile(repo_root)
    discovered: list[str] = []
    issues: list[TestAuditIssue] = []
    metadata: dict[str, TestMetadataEntry] = {}

    for root_rel in profile.paths.test_roots:
        tdir = repo_root / normalize_rel_path(root_rel)
        if not tdir.is_dir():
            continue
        for file_path in sorted(tdir.rglob("*")):
            if not file_path.is_file() or file_path.is_symlink():
                continue
            rel = file_path.relative_to(repo_root).as_posix()
            if "__pycache__" in rel or "node_modules" in rel:
                continue
            text = file_path.read_text(encoding="utf-8", errors="replace")
            if file_path.suffix == ".py" and (file_path.name.startswith("test_") or file_path.name.endswith("_test.py")):
                d, i, m = _audit_python_file(rel, text)
            elif file_path.suffix in {".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx"} and (
                ".test." in file_path.name or ".spec." in file_path.name
            ):
                d, i, m = _audit_js_ts_file(rel, text)
            elif file_path.name.endswith("_test.go"):
                d, i, m = _audit_go_file(rel, text)
            elif file_path.suffix == ".cs":
                d, i, m = _audit_csharp_file(rel, text)
            else:
                continue
            discovered.extend(d)
            issues.extend(i)
            metadata.update(m)
    return discovered, issues, metadata


# === テスト実行結果（JUnit / NUnit / JSON）読み込み ===


def collect_executed_test_results(results_paths: list[Path]) -> dict[str, str]:
    """JUnit XML / NUnit XML / JSON 結果ファイルからテスト別の合否を読み込む。"""
    results: dict[str, str] = {}
    for path in results_paths:
        if not path.is_file():
            continue
        if path.suffix.lower() == ".xml":
            try:
                root = ET.parse(path).getroot()
            except ET.ParseError:
                continue
            if root.tag in {"testsuite", "testsuites"}:
                for tc in root.iter("testcase"):
                    cls = tc.attrib.get("classname", "")
                    name = tc.attrib.get("name", "")
                    key = f"{cls}.{name}" if cls else name
                    if tc.find("failure") is not None or tc.find("error") is not None:
                        outcome = "Failed"
                    elif tc.find("skipped") is not None:
                        outcome = "Skipped"
                    else:
                        outcome = "Passed"
                    if key:
                        results[key] = outcome
            elif root.tag == "test-run":
                for tc in root.iter("test-case"):
                    fullname = tc.attrib.get("fullname") or tc.attrib.get("name") or ""
                    outcome = tc.attrib.get("result") or "Unknown"
                    if fullname:
                        results[fullname] = outcome
        elif path.suffix.lower() == ".json":
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and isinstance(data.get("cases"), list):
                for item in data["cases"]:
                    if isinstance(item, dict) and item.get("name"):
                        results[str(item["name"])] = str(item.get("status", "Unknown"))
    return results


def _match_test_outcome(declared: str, executed: dict[str, str]) -> str | None:
    """仕様に記載されたテスト参照表記（例: `test_calc::test_add` / `Class.Method`）を結果へ照合する。"""
    target = declared.strip()
    if target in executed:
        return executed[target]
    short = target.split("::")[-1].split(":")[-1].strip()
    for key, outcome in executed.items():
        if key in (target, short) or key.endswith(f".{short}") or key.endswith(f"::{short}"):
            return outcome
    return None


def compute_traceability(
    repo_root: Path,
    *,
    extra_specs: list[Path] | None = None,
    results_files: list[Path] | None = None,
) -> TraceabilityReport:
    """仕様・チェックID・テスト実装・テスト実行結果のトレーサビリティを集計する。"""
    profile = load_project_profile(repo_root)
    _, docs = check_specs(repo_root, extra_paths=extra_specs, run_openspec_cli=False)
    discovered, audit_issues, metadata = audit_project_tests(repo_root)

    candidate_results: list[Path] = list(results_files or [])
    if not candidate_results:
        if profile.commands.test_results_path:
            candidate_results.append(repo_root / normalize_rel_path(profile.commands.test_results_path))
        default_dir = repo_root / normalize_rel_path(profile.paths.artifacts_dir) / "test-results"
        if default_dir.is_dir():
            candidate_results.extend(sorted(default_dir.glob("*.xml")))
            candidate_results.extend(sorted(default_dir.glob("*.json")))

    executed = collect_executed_test_results(candidate_results)
    entries: list[SpecTraceEntry] = []

    for doc in docs:
        if doc.frontmatter is None:
            continue
        fm = doc.frontmatter
        matched: dict[str, str] = {}
        if not fm.tests:
            v_status = "UNVERIFIED"
        else:
            all_passed = True
            any_failed = False
            for ref in fm.tests:
                outcome = _match_test_outcome(ref, executed)
                matched[ref] = outcome or "NOT_RUN"
                if outcome is None:
                    all_passed = False
                elif outcome.lower() != "passed":
                    any_failed = True
                    all_passed = False
            v_status = "FAILED" if any_failed else ("VERIFIED" if all_passed else "UNVERIFIED")

        # チェックID単位の未検証判定（テスト1件だけの紐付けで全チェック検証済みにしない）
        unverified_checks: list[str] = []
        for cid in doc.check_ids:
            linked_refs = list(doc.check_test_refs.get(cid, []))
            for test_key, meta in metadata.items():
                if cid in meta.check_ids and test_key not in linked_refs:
                    linked_refs.append(test_key)
            if not linked_refs:
                unverified_checks.append(cid)
                continue
            cid_passed = any(
                (out := _match_test_outcome(ref, executed)) is not None and out.lower() == "passed"
                for ref in linked_refs
            )
            if not cid_passed:
                unverified_checks.append(cid)

        if unverified_checks and v_status == "VERIFIED":
            v_status = "UNVERIFIED"

        entries.append(
            SpecTraceEntry(
                spec_id=fm.spec_id,
                title=fm.title,
                status=fm.status,
                declared_tests=fm.tests,
                matched_results=matched,
                verification_status=v_status,
                declared_checks=list(doc.check_ids),
                unverified_checks=unverified_checks,
            )
        )

    report = TraceabilityReport(
        spec_entries=entries,
        test_audit_issues=audit_issues,
        discovered_tests=discovered,
        executed_test_results=executed,
        test_metadata=metadata,
    )

    out_path = repo_root / normalize_rel_path(profile.paths.artifacts_dir) / "reports" / "traceability.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return report
