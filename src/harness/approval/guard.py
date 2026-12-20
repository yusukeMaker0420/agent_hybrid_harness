"""保護対象変更の機械的検証ガードモジュール（多言語対応）。

@file src/harness/approval/guard.py
@description 実際の Git 差分と承認記録（approval.json）を突合し、
    未承認変更、承認範囲外変更、承認記録の改ざん、テストの無効化/スキップ、
    弱いアサーション、アサーション数の減少、正式画像の無断更新、品質ゲートの緩和、
    ガード自身の無断改変、仕様変更者メタデータの欠落をフェイルクローズで検出する。

Why:
    参照元の Unity/Python 向けガードを言語非依存へ拡張し、Python / JS / TS / Go / C# /
    PHP / Java / Rust のテスト劣化や設定改変を共通 Core で確実に検出するため。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

from harness.approval.manager import (
    approval_file_path,
    compute_approval_digest,
    compute_proposal_hash,
    compute_scope_hash,
    is_forbidden_approver,
    verify_approval_signature,
)
from harness.core.config import load_project_profile
from harness.core.git_ops import (
    collect_changed_entries,
    collect_git_attribution,
    get_head_commit,
    is_ancestor,
    read_file_at_ref,
    resolve_commit,
    resolve_tree,
)
from harness.core.models import (
    ApprovalRecord,
    ApprovalSpecChange,
    ApprovalTestChange,
    ProjectProfile,
    ProtectedPathsConfig,
    SpecFrontmatter,
)
from harness.core.paths import ensure_within_repo, matches_any_glob, normalize_rel_path, sha256_file

# === 多言語テスト劣化・ゲート緩和検出パターン ===

DIFF_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
HUNK_RANGE_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

TEST_SKIP_PATTERNS = [
    re.compile(r"(?:@pytest\.mark\.(?:skip|xfail)\b|\bpytest\.skip\s*\()"),  # Python pytest
    re.compile(r"@unittest\.skip\b"),  # Python unittest
    re.compile(r"\b(?:describe|it|test)\.(?:skip|todo)\s*\("),  # JS/TS Jest/Vitest/Node test
    re.compile(r"\bx(?:describe|it|test)\s*\("),  # JS/TS xit/xdescribe
    re.compile(r"\[[^\]]*\bIgnore\b"),  # C# NUnit
    re.compile(r"\bt\.Skip(?:f|Now)?\s*\("),  # Go testing
    re.compile(r"@(?:Disabled|Ignore)\b"),  # Java JUnit
    re.compile(r"#\[\s*ignore\b"),  # Rust
    re.compile(r"\bmarkTestSkipped\s*\("),  # PHPUnit
]

WEAK_ASSERT_PATTERNS = [
    re.compile(r"^\s*assert\s+(?:True|1|not\s+False)\s*$"),
    re.compile(r"^\s*assert\s+(?:True\s*==\s*True|1\s*==\s*1|['\"]{2}\s*==\s*['\"]{2})\s*$"),
    re.compile(r"\bAssert\.(?:Pass\s*\(|IsTrue\s*\(\s*true\s*\)|That\s*\(\s*true\b)"),
    re.compile(r"\bexpect\s*\(\s*true\s*\)\.(?:toBe|toEqual|toStrictEqual)\s*\(\s*true\s*\)"),
    re.compile(r"\bassert\.(?:ok|strictEqual|equal)\s*\(\s*true(?:\s*,\s*true)?\s*\)"),
    re.compile(r"\bassertTrue\s*\(\s*true\s*\)"),
]

COMMENTED_ASSERT_RE = re.compile(
    r"^\s*(?:#|//)\s*(?:assert\b|expect\s*\(|(?:Assert|CollectionAssert|StringAssert)\.|assert_(?:eq|ne)?!\s*\(|\$this->assert[A-Za-z0-9_]+\s*\()"
)

LOOSE_ASSERT_PATTERNS = [
    re.compile(r"\bis\s+not\s+None\b"),
    re.compile(r"!=\s*None\b"),
    re.compile(r"\bisinstance\s*\("),
    re.compile(r">=\s*0\b"),
    re.compile(r"\bin\s*\(\s*(?:True|False)\s*,\s*(?:True|False)\s*\)"),
    re.compile(r"\bassert\.ok\s*\("),
    re.compile(r"\bassert\.notEqual\s*\([^,]+,\s*(?:null|undefined|None)\s*\)"),
    re.compile(r"\.(?:toBeDefined|toBeTruthy)\s*\(\s*\)"),
    re.compile(r"\b(?:assertNotNull|Assert\.IsNotNull)\s*\("),
    re.compile(r"!=\s*(?:''|\"\")"),
    re.compile(r"\bpytest\.raises\s*\(\s*(?:Exception|BaseException)\s*\)"),
]

STRICT_ASSERT_PATTERNS = [
    re.compile(r"=="),
    re.compile(r"\b(?:assertEqual|assert_eq!|Assert\.AreEqual|Assert\.That)\s*\("),
    re.compile(r"\bassert\.(?:equal|strictEqual|deepEqual|deepStrictEqual)\s*\("),
    re.compile(r"\.(?:toBe|toEqual|toStrictEqual)\s*\("),
    re.compile(r"\bpytest\.raises\s*\(\s*(?!(?:Exception|BaseException)\s*\))[A-Za-z_][A-Za-z0-9_.]*"),
]

ASSERT_LINE_PATTERNS = [
    re.compile(r"\bpytest\.raises\s*\("),  # Python pytest.raises
    re.compile(r"^\s*assert\b"),  # Python
    re.compile(r"\b(?:assert|assertEqual|assertTrue|assertFalse|assertRaises|assertIn)\s*\("),  # unittest / Node assert
    re.compile(r"\bassert\.[A-Za-z_][A-Za-z0-9_]*\s*\("),  # Node assert.* / Go testify
    re.compile(r"\bexpect\s*\("),  # JS/TS Jest/Vitest/Playwright
    re.compile(r"\b(?:Assert|CollectionAssert|StringAssert|LogAssert)\."),  # C# NUnit
    re.compile(r"\b(?:t\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)|require\.|assert\.)"),  # Go
    re.compile(r"\bassert_(?:eq|ne)?!\s*\("),  # Rust
    re.compile(r"\$this->assert[A-Za-z0-9_]+\s*\("),  # PHPUnit
]

QUALITY_BOOL_FALSE_RE = re.compile(
    r"^\s*(fail_on_[a-z0-9_]+|require_[a-z0-9_]+|forbid_[a-z0-9_]+|enabled)\s*:\s*false\b"
)
QUALITY_BOOL_TRUE_RE = re.compile(
    r"^\s*(fail_on_[a-z0-9_]+|require_[a-z0-9_]+|forbid_[a-z0-9_]+|enabled)\s*:\s*true\b"
)

PY_TEST_DEF_RE = re.compile(r"^(\s*)(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\(")
PY_ANY_DEF_RE = re.compile(r"^(\s*)(?:(?:async\s+)?def|class)\s+[A-Za-z_][A-Za-z0-9_]*")
JS_TEST_DEF_RE = re.compile(r"""^\s*(?:it|test)\s*\(\s*["'`]([^"'`]+)["'`]""")
JS_OBJ_TEST_NAME_RE = re.compile(r"""^\s*name\s*:\s*["'`]([^"'`]+)["'`]""")
GO_TEST_DEF_RE = re.compile(r"^\s*func\s+(Test[A-Za-z0-9_]+)\s*\(")
CS_TEST_METHOD_DEF_RE = re.compile(
    r"(?:\[[^\]]+\]\s*)*(?:public|private|internal)\s+(?:IEnumerator|void|async\s+Task)\s+([A-Za-z_][A-Za-z0-9_]*)\s*\("
)

SPEC_ID_ANY_RE = re.compile(r"\b(SPEC-(?:[A-Z0-9]+-)*\d+)\b")
CHK_ID_ANY_RE = re.compile(r"\b(CHK-(?:[A-Z0-9]+-)*\d+)\b")
SPEC_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
FRONTMATTER_ATTRIBUTION_KEYS = {
    "last_modified_by",
    "last_modified_at",
    "approval_ref",
    "approved_by",
    "modified_by_tool",
    "last_change_id",
}

PLACEHOLDER_VALUES = {"", "developer-name", "未割当", "example", "todo", "tbd"}
ProtectedCategory = Literal["generated", "spec", "test", "screenshot", "gate", "guard"]


@dataclass
class GuardIssue:
    """承認ガード検証で検出された個別の違反。"""

    code: str
    path: str
    message: str


@dataclass
class GuardCheckResult:
    """承認ガード検証全体の判定結果。"""

    ok: bool
    checked_paths: list[str] = field(default_factory=list)
    protected_changes: list[str] = field(default_factory=list)
    issues: list[GuardIssue] = field(default_factory=list)
    approval_record_path: str | None = None
    authenticity_status: str = "not_applicable"
    warnings: list[str] = field(default_factory=list)

    @property
    def errors(self) -> list[str]:
        return [f"[{item.code}] {item.path}: {item.message}" for item in self.issues]


# === パス分類 ===


def classify_protected_path(rel_path: str, profile: ProjectProfile) -> ProtectedCategory | None:
    """ファイルパスを保護区分（generated / spec / test / screenshot / gate / guard / None）へ分類する。

    Why:
        harness.yaml が paths.* のみ上書きして protected_paths を省略している既存プロジェクト
        （例: openspec/specs やルート contracts/）で、既定パスの docs/ 統一によって保護が
        暗黙に外れるのを防ぐため、明示設定されたパスディレクトリも常に保護判定へ含める。
    """
    pp = profile.protected_paths
    specs_dir = normalize_rel_path(profile.paths.specs_dir).rstrip("/")
    screens_dir = normalize_rel_path(profile.paths.screens_dir).rstrip("/")
    contracts_dir = normalize_rel_path(profile.paths.contracts_dir).rstrip("/")
    dynamic_screenshots = [*pp.screenshots, f"{screens_dir}/assets/**"]
    dynamic_specs = [*pp.specs, f"{specs_dir}/**", f"{screens_dir}/*.md"]
    dynamic_contracts = [*pp.contracts, f"{contracts_dir}/**"]

    if matches_any_glob(rel_path, pp.generated_excluded):
        return "generated"
    if matches_any_glob(rel_path, dynamic_screenshots):
        return "screenshot"
    if matches_any_glob(rel_path, dynamic_specs) or matches_any_glob(rel_path, dynamic_contracts):
        return "spec"
    if matches_any_glob(rel_path, pp.tests):
        return "test"
    if matches_any_glob(rel_path, pp.gates_and_runners):
        return "gate"
    if matches_any_glob(rel_path, pp.guard_system):
        return "guard"
    return None


# === 承認記録の整合性検証 ===


def verify_approval_record_integrity(
    record: ApprovalRecord,
    profile: ProjectProfile,
) -> list[GuardIssue]:
    """承認レコードのステータス・ハッシュ固定・自己承認禁止を検証する。"""
    issues: list[GuardIssue] = []
    changes_dir = normalize_rel_path(profile.paths.changes_dir)
    rel_hint = f"{changes_dir}/{record.change_id}/{profile.approval_guard.approval_record_filename}"

    if record.status not in ("approved", "partially_approved"):
        issues.append(
            GuardIssue(
                code="UNAPPROVED_PROTECTED_CHANGE",
                path=rel_hint,
                message=f"承認状態が '{record.status}' のため保護対象の変更は許可されません。",
            )
        )
        return issues

    if record.proposal_hash != compute_proposal_hash(record):
        issues.append(
            GuardIssue(
                code="APPROVAL_TAMPERED",
                path=rel_hint,
                message="承認後の提案内容ハッシュ (proposal_hash) が一致しません。",
            )
        )
    if record.scope_hash != compute_scope_hash(record):
        issues.append(
            GuardIssue(
                code="APPROVAL_TAMPERED",
                path=rel_hint,
                message="承認後の許可範囲ハッシュ (scope_hash) が一致しません。",
            )
        )
    if record.approval_digest != compute_approval_digest(record):
        issues.append(
            GuardIssue(
                code="APPROVAL_TAMPERED",
                path=rel_hint,
                message="承認レコード全体ダイジェスト (approval_digest) が一致しません。",
            )
        )


    if not record.approver or (
        profile.approval_guard.forbid_self_approval
        and is_forbidden_approver(record.approver, record, profile)
    ):
        issues.append(
            GuardIssue(
                code="SELF_APPROVAL_FORBIDDEN",
                path=rel_hint,
                message=f"不正または AI 識別子の承認者 '{record.approver}' が設定されています。",
            )
        )

    return issues


# === 差分解析・テスト劣化/ゲート緩和/仕様変更者メタデータ検査 ===


def split_diff_by_file(diff_text: str) -> dict[str, list[str]]:
    """unified diff をファイルパスごとの行リストへ分割する。"""
    per_file: dict[str, list[str]] = {}
    current_path: str | None = None
    for line in diff_text.splitlines():
        match = DIFF_HEADER_RE.match(line)
        if match:
            current_path = normalize_rel_path(match.group(2))
            per_file.setdefault(current_path, [])
        elif current_path is not None:
            per_file[current_path].append(line)
    return per_file


HUNK_BOTH_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _extract_changed_old_and_new_lines(diff_lines: list[str]) -> tuple[set[int], set[int]]:
    """unified diff から旧ファイル側の変更行番号集合と新ファイル側の変更行番号集合を抽出する。"""
    old_changed: set[int] = set()
    new_changed: set[int] = set()
    old_cur = 0
    new_cur = 0
    in_hunk = False
    hunk_removed: list[tuple[int, str]] = []
    hunk_added: list[tuple[int, str]] = []

    def _flush_hunk() -> None:
        # `\ No newline at end of file` 等で内容が同一の前後行がペアになった場合は変更扱いから除外する
        if len(hunk_removed) == 1 and len(hunk_added) >= 1 and hunk_removed[0][1] == hunk_added[0][1]:
            rem_list = hunk_removed[1:]
            add_list = hunk_added[1:]
        else:
            rem_list = hunk_removed
            add_list = hunk_added
        for ln, _ in rem_list:
            old_changed.add(ln)
        for ln, _ in add_list:
            new_changed.add(ln)
        hunk_removed.clear()
        hunk_added.clear()

    for line in diff_lines:
        match = HUNK_BOTH_RE.match(line)
        if match:
            _flush_hunk()
            old_cur = int(match.group(1))
            new_cur = int(match.group(3))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            hunk_added.append((new_cur, line[1:]))
            new_cur += 1
        elif line.startswith("-") and not line.startswith("---"):
            hunk_removed.append((old_cur, line[1:]))
            old_cur += 1
        elif line.startswith(" "):
            old_cur += 1
            new_cur += 1
    _flush_hunk()
    return old_changed, new_changed


def _find_modified_test_methods_in_text(rel_path: str, text: str, changed_lines: set[int]) -> list[str]:
    """指定テキストと変更行番号集合から、変更または削除されたテスト関数・ケース名を抽出する。"""
    if not text or not changed_lines:
        return []
    lines = text.splitlines()
    touched: list[str] = []

    if rel_path.endswith(".py"):
        test_defs: list[tuple[int, int, str]] = []
        for idx, ln in enumerate(lines, start=1):
            m_test = PY_TEST_DEF_RE.match(ln)
            if m_test:
                test_defs.append((idx, len(m_test.group(1)), m_test.group(2)))
        for def_ln, indent, name in test_defs:
            start_ln = def_ln
            for back in range(def_ln - 1, 0, -1):
                bline = lines[back - 1]
                bstripped = bline.lstrip()
                bindent = len(bline) - len(bstripped)
                if bindent == indent and bstripped.startswith("@"):
                    start_ln = back
                elif not bstripped:
                    break
                else:
                    break
            end_ln = def_ln
            for fwd in range(def_ln + 1, len(lines) + 1):
                fline = lines[fwd - 1]
                fstripped = fline.lstrip()
                if not fstripped or fstripped.startswith("#"):
                    continue
                findent = len(fline) - len(fstripped)
                if findent <= indent:
                    break
                end_ln = fwd
            if any(start_ln <= cl <= end_ln for cl in changed_lines):
                touched.append(name)
    elif rel_path.endswith((".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx")):
        spans: list[tuple[int, int, str]] = []
        for idx, ln in enumerate(lines, start=1):
            if m := JS_TEST_DEF_RE.match(ln):
                spans.append((idx, idx, m.group(1)))
            elif m_obj := JS_OBJ_TEST_NAME_RE.match(ln):
                # `{ name: "...", run() { ... } }` 形式のオブジェクト境界を波括弧で追跡
                obj_start = idx
                for back in range(idx - 1, max(0, idx - 4), -1):
                    if "{" in lines[back - 1]:
                        obj_start = back
                        break
                depth = 0
                obj_end = len(lines)
                started = False
                for scan in range(obj_start, len(lines) + 1):
                    for ch in lines[scan - 1]:
                        if ch == "{":
                            depth += 1
                            started = True
                        elif ch == "}":
                            depth -= 1
                    if started and depth <= 0:
                        obj_end = scan
                        break
                spans.append((obj_start, obj_end, m_obj.group(1)))
        # it/test(...) は次の it/test までを補完
        resolved_spans: list[tuple[int, int, str]] = []
        for i, (s_ln, e_ln, name) in enumerate(spans):
            if s_ln == e_ln:
                next_s = spans[i + 1][0] - 1 if i + 1 < len(spans) else len(lines)
                resolved_spans.append((s_ln, max(e_ln, next_s), name))
            else:
                resolved_spans.append((s_ln, e_ln, name))
        for start_ln, end_ln, name in resolved_spans:
            while end_ln > start_ln and not lines[end_ln - 1].strip():
                end_ln -= 1
            if any(start_ln <= cl <= end_ln for cl in changed_lines):
                touched.append(name)
    elif rel_path.endswith(".go"):
        defs = [
            (idx, m.group(1))
            for idx, ln in enumerate(lines, start=1)
            if (m := GO_TEST_DEF_RE.match(ln))
        ]
        for i, (start_ln, name) in enumerate(defs):
            end_ln = (defs[i + 1][0] - 1) if i + 1 < len(defs) else len(lines)
            while end_ln > start_ln and not lines[end_ln - 1].strip():
                end_ln -= 1
            if any(start_ln <= cl <= end_ln for cl in changed_lines):
                touched.append(name)
    elif rel_path.endswith(".cs"):
        for match in CS_TEST_METHOD_DEF_RE.finditer(text):
            name = match.group(1)
            start_ln = text[: match.start()].count("\n") + 1
            open_idx = text.find("{", match.end())
            if open_idx == -1:
                continue
            depth = 0
            end_idx = open_idx
            for pos in range(open_idx, len(text)):
                if text[pos] == "{":
                    depth += 1
                elif text[pos] == "}":
                    depth -= 1
                    if depth == 0:
                        end_idx = pos
                        break
            end_ln = text[:end_idx].count("\n") + 1
            if any(start_ln <= cl <= end_ln for cl in changed_lines):
                touched.append(name)
    return touched


def _find_modified_test_methods(
    repo_root: Path,
    rel_path: str,
    diff_lines: list[str],
    *,
    base_ref: str | None = None,
) -> list[str]:
    """変更前後双方のファイルから変更・削除されたテスト関数・テストケース名を抽出する。"""
    if not diff_lines:
        return []
    old_changed, new_changed = _extract_changed_old_and_new_lines(diff_lines)
    touched: list[str] = []

    target = repo_root / rel_path
    if target.is_file() and new_changed:
        new_text = target.read_text(encoding="utf-8", errors="replace")
        touched.extend(_find_modified_test_methods_in_text(rel_path, new_text, new_changed))

    if base_ref and old_changed:
        try:
            old_text = read_file_at_ref(repo_root, base_ref, rel_path)
        except Exception:  # noqa: BLE001
            old_text = None
        if old_text:
            for name in _find_modified_test_methods_in_text(rel_path, old_text, old_changed):
                if name not in touched:
                    touched.append(name)
    return touched


def _is_assertion_line(line: str) -> bool:
    return any(pattern.search(line) for pattern in ASSERT_LINE_PATTERNS)


def _classify_assertion_strength(line: str) -> Literal["weak", "strict", "neutral"] | None:
    """アサーション行の厳格度を判定する（同件数のまま期待値を緩和する改変の検出用）。"""
    if not _is_assertion_line(line):
        return None
    if any(pat.search(line) for pat in WEAK_ASSERT_PATTERNS):
        return "weak"
    # 複合式（例: `assert x is not None and x == 2`）の誤爆を防ぐため厳格条件を優先判定する
    if any(pat.search(line) for pat in STRICT_ASSERT_PATTERNS):
        return "strict"
    if any(pat.search(line) for pat in LOOSE_ASSERT_PATTERNS):
        return "weak"
    return "neutral"


def _inspect_test_diff_lines(
    repo_root: Path,
    rel_path: str,
    diff_lines: list[str],
    op_code: str,
    approved_entries: list[ApprovalTestChange],
    *,
    base_ref: str | None = None,
) -> list[GuardIssue]:
    """テストファイル差分から無効化・弱アサーション・意味上の期待値緩和・範囲外メソッド変更を検出する。"""
    issues: list[GuardIssue] = []
    added_lines = [ln[1:] for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++")]
    removed_lines = [ln[1:] for ln in diff_lines if ln.startswith("-") and not ln.startswith("---")]

    # メソッド・テストケース単位の承認IDが明示されている場合、承認外のテスト変更・削除を検出
    file_stem = Path(rel_path).stem
    if op_code in ("M", "A") and approved_entries:
        specific_ids: set[str] = set()
        for entry in approved_entries:
            tid = entry.test_id.strip()
            if tid == file_stem:
                continue
            if "::" in tid or "." in tid:
                specific_ids.add(tid)
                specific_ids.add(tid.split("::")[-1].split(".")[-1].strip())
            elif tid.startswith(("test_", "Test")):
                specific_ids.add(tid)
        if specific_ids:
            for method_name in _find_modified_test_methods(
                repo_root, rel_path, diff_lines, base_ref=base_ref
            ):
                short_name = method_name.split("::")[-1].split(".")[-1].strip()
                if method_name not in specific_ids and short_name not in specific_ids:
                    issues.append(
                        GuardIssue(
                            code="OUT_OF_APPROVAL_SCOPE",
                            path=rel_path,
                            message=f"承認対象外のテストケース '{method_name}' が変更または削除されています。",
                        )
                    )

    for line in added_lines:
        if any(pat.search(line) for pat in TEST_SKIP_PATTERNS):
            issues.append(
                GuardIssue(
                    code="TEST_SKIPPED",
                    path=rel_path,
                    message=f"テストのスキップ・無効化記述が追加されています: {line.strip()}",
                )
            )
        if any(pat.search(line) for pat in WEAK_ASSERT_PATTERNS):
            issues.append(
                GuardIssue(
                    code="EXPECTATION_WEAKENED",
                    path=rel_path,
                    message=f"常に成功する弱いアサーションが追加されています: {line.strip()}",
                )
            )
        if COMMENTED_ASSERT_RE.search(line):
            issues.append(
                GuardIssue(
                    code="EXPECTATION_WEAKENED",
                    path=rel_path,
                    message=f"アサーションのコメントアウトが追加されています: {line.strip()}",
                )
            )

    removed_asserts = sum(1 for ln in removed_lines if _is_assertion_line(ln))
    added_asserts = sum(1 for ln in added_lines if _is_assertion_line(ln))

    if op_code != "D" and removed_asserts > added_asserts:
        allow_reduction = any(
            e.operation in ("delete", "modify")
            and bool(e.after_condition or e.after_expectation)
            and bool(e.lost_verification_capability)
            for e in approved_entries
        )
        if not allow_reduction:
            issues.append(
                GuardIssue(
                    code="ASSERTION_REMOVED",
                    path=rel_path,
                    message=(
                        f"アサーション数が減少しています（削除 {removed_asserts} 件 / 追加 {added_asserts} 件）。"
                    ),
                )
            )

    # アサーション件数が同じでも、厳格な値検証を存在/型/恒真チェックへ置換した緩和を検出
    removed_strengths = [_classify_assertion_strength(ln) for ln in removed_lines]
    added_strengths = [_classify_assertion_strength(ln) for ln in added_lines]
    removed_strict = sum(1 for s in removed_strengths if s == "strict")
    added_strict = sum(1 for s in added_strengths if s == "strict")
    removed_weak = sum(1 for s in removed_strengths if s == "weak")
    added_weak = sum(1 for s in added_strengths if s == "weak")

    if op_code != "D" and removed_strict > added_strict and added_weak > removed_weak:
        allow_weakening = any(
            e.operation in ("delete", "modify")
            and bool(e.after_expectation)
            and bool(e.lost_verification_capability)
            for e in approved_entries
        )
        if not allow_weakening:
            issues.append(
                GuardIssue(
                    code="EXPECTATION_WEAKENED",
                    path=rel_path,
                    message=(
                        "厳格な検証条件が緩い存在・型・恒真アサーションへ置き換えられています"
                        f"（厳格削除 {removed_strict} 件 -> 厳格追加 {added_strict} 件 / 緩和追加 {added_weak} 件）。"
                    ),
                )
            )
    return issues


def _inspect_quality_gate_diff(rel_path: str, diff_lines: list[str]) -> list[GuardIssue]:
    """プロファイル・品質ゲート設定の緩和（`true` -> `false`）を検出する。"""
    if not rel_path.endswith((".yaml", ".yml")):
        return []
    issues: list[GuardIssue] = []
    removed_true_keys = {
        m.group(1)
        for ln in diff_lines
        if ln.startswith("-") and not ln.startswith("---")
        if (m := QUALITY_BOOL_TRUE_RE.match(ln[1:]))
    }
    for ln in diff_lines:
        if ln.startswith("+") and not ln.startswith("+++"):
            match = QUALITY_BOOL_FALSE_RE.match(ln[1:])
            if match and match.group(1) in removed_true_keys:
                issues.append(
                    GuardIssue(
                        code="QUALITY_GATE_RELAXED",
                        path=rel_path,
                        message=f"品質ゲート条件 '{match.group(1)}' が true から false へ緩和されています。",
                    )
                )
    return issues


def _split_frontmatter_quick(text: str) -> tuple[dict[str, object] | None, str | None]:
    if not text.startswith("---"):
        return None, "YAML frontmatter が先頭に存在しません。"
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None, "YAML frontmatter の終端 `---` がありません。"
    try:
        loaded = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError as exc:
        return None, f"YAML 解析エラー: {exc}"
    if not isinstance(loaded, dict):
        return None, "YAML frontmatter はマッピング形式である必要があります。"
    return loaded, None


def _read_new_file_text(repo_root: Path, rel_path: str, head_ref: str | None) -> str | None:
    if head_ref:
        return read_file_at_ref(repo_root, head_ref, rel_path)
    target = repo_root / rel_path
    if not target.is_file():
        return None
    return target.read_text(encoding="utf-8", errors="replace")


def _load_profile_at_ref(repo_root: Path, ref: str | None) -> tuple[ProjectProfile | None, str | None]:
    """指定 Git 参照時点の harness.yaml / .harness/profile.yaml を読み込む。"""
    if not ref:
        return None, None
    for rel in ("harness.yaml", ".harness/profile.yaml"):
        raw_text = read_file_at_ref(repo_root, ref, rel)
        if raw_text is None:
            continue
        try:
            data = yaml.safe_load(raw_text)
            if isinstance(data, dict):
                return ProjectProfile.model_validate(data), None
            return None, f"{rel} の内容がマッピング形式ではありません。"
        except Exception as exc:  # noqa: BLE001
            return None, f"{rel} の解析に失敗しました: {exc}"
    return None, None


def _inspect_profile_tampering(base_profile: ProjectProfile, current_profile: ProjectProfile) -> list[GuardIssue]:
    """基準ブランチ/コミットからプロファイル上のガード・保護パス・品質ゲート・安全設定が緩和されていないか検証する。"""
    issues: list[GuardIssue] = []

    if base_profile.approval_guard.enabled and not current_profile.approval_guard.enabled:
        issues.append(
            GuardIssue(
                code="GUARD_DISABLED",
                path="harness.yaml",
                message="approval_guard.enabled が true から false へ無効化されています。",
            )
        )

    for field_name in (
        "require_batch_approval",
        "forbid_self_approval",
        "require_git_user_name",
        "require_spec_attribution_on_modify",
        "require_signed_approval",
        "require_authentic_approval_in_ci",
    ):
        if getattr(base_profile.approval_guard, field_name) and not getattr(current_profile.approval_guard, field_name):
            issues.append(
                GuardIssue(
                    code="QUALITY_GATE_RELAXED",
                    path="harness.yaml",
                    message=f"approval_guard.{field_name} が true から false へ緩和されています。",
                )
            )

    removed_forbidden = sorted(
        {n.lower() for n in base_profile.approval_guard.forbidden_approver_names}
        - {n.lower() for n in current_profile.approval_guard.forbidden_approver_names}
    )
    if removed_forbidden:
        issues.append(
            GuardIssue(
                code="PROTECTED_PATHS_WEAKENED",
                path="harness.yaml",
                message=f"approval_guard.forbidden_approver_names から禁止名が削除されています: {removed_forbidden}",
            )
        )

    for field_name in (
        "fail_on_zero_tests",
        "fail_on_missing_test_results",
        "fail_on_unverified_specs_in_strict",
        "fail_on_missing_evidence_citation",
        "fail_on_sample_in_official_specs",
        "fail_on_sync_drift",
        "fail_on_integrity_mismatch",
        "require_independent_reviewer",
        "require_signed_attestation",
        "require_openspec_cli",
    ):
        if getattr(base_profile.gates, field_name) and not getattr(current_profile.gates, field_name):
            issues.append(
                GuardIssue(
                    code="QUALITY_GATE_RELAXED",
                    path="harness.yaml",
                    message=f"gates.{field_name} が true から false へ緩和されています。",
                )
            )

    for proj_flag in ("has_ui", "has_database", "has_api"):
        if getattr(base_profile.project, proj_flag) and not getattr(current_profile.project, proj_flag):
            issues.append(
                GuardIssue(
                    code="QUALITY_GATE_RELAXED",
                    path="harness.yaml",
                    message=f"project.{proj_flag} が true から false へ無効化されています。",
                )
            )

    for safety_flag in ("forbid_desktop_input_takeover", "forbid_production_db_access"):
        if getattr(base_profile.safety, safety_flag) and not getattr(current_profile.safety, safety_flag):
            issues.append(
                GuardIssue(
                    code="QUALITY_GATE_RELAXED",
                    path="harness.yaml",
                    message=f"safety.{safety_flag} が true から false へ緩和されています。",
                )
            )
    if not base_profile.safety.allow_network and current_profile.safety.allow_network:
        issues.append(
            GuardIssue(
                code="QUALITY_GATE_RELAXED",
                path="harness.yaml",
                message="safety.allow_network が false から true へ緩和されています。",
            )
        )

    for bucket in ("specs", "contracts", "tests", "screenshots", "gates_and_runners", "guard_system"):
        base_set = set(getattr(base_profile.protected_paths, bucket))
        curr_set = set(getattr(current_profile.protected_paths, bucket))
        removed = sorted(base_set - curr_set)
        if removed:
            issues.append(
                GuardIssue(
                    code="PROTECTED_PATHS_WEAKENED",
                    path="harness.yaml",
                    message=f"protected_paths.{bucket} から保護対象パターンが削除されています: {removed}",
                )
            )

    added_excl = sorted(
        set(current_profile.protected_paths.generated_excluded) - set(base_profile.protected_paths.generated_excluded)
    )
    if added_excl:
        issues.append(
            GuardIssue(
                code="PROTECTED_PATHS_WEAKENED",
                path="harness.yaml",
                message=f"protected_paths.generated_excluded に除外パターンが追加されています: {added_excl}",
            )
        )
    return issues


def _merge_effective_profile(base_profile: ProjectProfile | None, current_profile: ProjectProfile) -> ProjectProfile:
    """基準側の保護パスと厳格フラグを維持した実効プロファイルを構築する（無断緩和を無効化）。"""
    if base_profile is None:
        return current_profile

    merged = current_profile.model_copy(deep=True)
    bp = base_profile.protected_paths
    cp = current_profile.protected_paths
    merged.protected_paths = ProtectedPathsConfig(
        specs=list(dict.fromkeys([*bp.specs, *cp.specs])),
        contracts=list(dict.fromkeys([*bp.contracts, *cp.contracts])),
        tests=list(dict.fromkeys([*bp.tests, *cp.tests])),
        screenshots=list(dict.fromkeys([*bp.screenshots, *cp.screenshots])),
        gates_and_runners=list(dict.fromkeys([*bp.gates_and_runners, *cp.gates_and_runners])),
        guard_system=list(dict.fromkeys([*bp.guard_system, *cp.guard_system])),
        generated_excluded=list(bp.generated_excluded),
    )
    merged.approval_guard.forbidden_approver_names = list(
        dict.fromkeys([*base_profile.approval_guard.forbidden_approver_names, *current_profile.approval_guard.forbidden_approver_names])
    )
    for field_name in (
        "enabled",
        "require_batch_approval",
        "forbid_self_approval",
        "require_git_user_name",
        "require_spec_attribution_on_modify",
        "require_signed_approval",
        "require_authentic_approval_in_ci",
    ):
        setattr(
            merged.approval_guard,
            field_name,
            bool(getattr(base_profile.approval_guard, field_name) or getattr(current_profile.approval_guard, field_name)),
        )
    for proj_flag in ("has_ui", "has_database", "has_api"):
        setattr(
            merged.project,
            proj_flag,
            bool(getattr(base_profile.project, proj_flag) or getattr(current_profile.project, proj_flag)),
        )
    return merged


def _analyze_markdown_lines(text: str) -> tuple[int, dict[int, tuple[list[str], str | None, str | None]], set[str]]:
    """仕様 Markdown の各行について frontmatter 境界・見出し階層・SPEC/CHK コンテキストを解析する。"""
    lines = text.splitlines()
    fm_end = 0
    if lines and lines[0].strip() == "---":
        for idx in range(2, len(lines) + 1):
            if lines[idx - 1].strip() == "---":
                fm_end = idx
                break

    h_stack: dict[int, str] = {}
    heading_spec_ids: set[str] = set()
    line_meta: dict[int, tuple[list[str], str | None, str | None]] = {}
    in_fence = False

    for idx, ln in enumerate(lines, start=1):
        if idx > fm_end:
            stripped = ln.strip()
            if stripped.startswith(("```", "~~~")):
                in_fence = not in_fence
            elif not in_fence:
                m_head = SPEC_HEADING_RE.match(ln)
                if m_head:
                    level = len(m_head.group(1))
                    title = m_head.group(2).strip()
                    h_stack[level] = title
                    for lv in list(h_stack):
                        if lv > level:
                            del h_stack[lv]
                    for sid in SPEC_ID_ANY_RE.findall(title):
                        heading_spec_ids.add(sid)

        headings = [h_stack[k] for k in sorted(h_stack)]
        enc_spec: str | None = None
        enc_chk: str | None = None
        for h in reversed(headings):
            if enc_spec is None and (ms := SPEC_ID_ANY_RE.search(h)):
                enc_spec = ms.group(1)
            if enc_chk is None and (mc := CHK_ID_ANY_RE.search(h)):
                enc_chk = mc.group(1)
        line_meta[idx] = (headings, enc_spec, enc_chk)

    return fm_end, line_meta, heading_spec_ids


def _inspect_spec_scope(
    repo_root: Path,
    rel_path: str,
    diff_lines: list[str],
    op_code: str,
    spec_entries: list[ApprovalSpecChange],
    *,
    base_ref: str | None = None,
    head_ref: str | None = None,
) -> list[GuardIssue]:
    """同一仕様ファイル内の承認外 SPEC-XXX / CHK-XXX / preserved_specs / セクション変更を検出する。"""
    if op_code != "M" or not spec_entries or not rel_path.endswith(".md"):
        return []

    has_granular_constraint = any(
        e.preserved_specs or e.target_check_ids or e.target_sections for e in spec_entries
    )
    new_text = _read_new_file_text(repo_root, rel_path, head_ref) or ""
    old_text = (read_file_at_ref(repo_root, base_ref, rel_path) if base_ref else None) or ""
    if not new_text and not old_text:
        return []

    new_fm_end, new_meta, new_head_specs = _analyze_markdown_lines(new_text)
    old_fm_end, old_meta, old_head_specs = _analyze_markdown_lines(old_text)
    all_head_specs = new_head_specs | old_head_specs

    if not has_granular_constraint and len(all_head_specs) <= 1:
        return []

    old_changed, new_changed = _extract_changed_old_and_new_lines(diff_lines)
    touched_spec_ids: set[str] = set()
    touched_check_ids: set[str] = set()
    touched_headings: list[str] = []
    changed_body_records: list[tuple[int, str, list[str]]] = []

    def _scan_side(text: str, changed_set: set[int], fm_end: int, meta: dict[int, tuple[list[str], str | None, str | None]], collect_body: bool) -> None:
        lines = text.splitlines()
        for ln in sorted(changed_set):
            if ln < 1 or ln > len(lines):
                continue
            line_text = lines[ln - 1]
            if ln <= fm_end:
                key = line_text.split(":", 1)[0].strip()
                if key in FRONTMATTER_ATTRIBUTION_KEYS:
                    continue
            headings, enc_spec, enc_chk = meta.get(ln, ([], None, None))
            touched_headings.extend(headings)
            if enc_spec:
                touched_spec_ids.add(enc_spec)
            if enc_chk:
                touched_check_ids.add(enc_chk)
            if ln > fm_end:
                # 通常の本文相互参照で誤爆しないよう SPEC_ID は見出しコンテキスト(enc_spec)のみから判定する
                touched_check_ids.update(CHK_ID_ANY_RE.findall(line_text))
                if collect_body and line_text.strip() and not line_text.strip().startswith("```"):
                    changed_body_records.append((ln, line_text, headings))

    _scan_side(new_text, new_changed, new_fm_end, new_meta, True)
    _scan_side(old_text, old_changed, old_fm_end, old_meta, False)

    issues: list[GuardIssue] = []

    # 1. preserved_specs への変更禁止
    preserved_items = [p.strip() for e in spec_entries for p in e.preserved_specs if p.strip()]
    for item in dict.fromkeys(preserved_items):
        is_id = bool(re.fullmatch(r"[A-Z]+(?:-[A-Z0-9]+)*-\d+", item))
        hit = False
        if is_id:
            if (
                item in touched_check_ids
                or item in touched_spec_ids
                or any(re.search(rf"\b{re.escape(item)}\b", h) for h in touched_headings)
            ):
                hit = True
        else:
            low = item.lower()
            if any(low in h.lower() for h in touched_headings) or any(
                low in txt.lower() for _, txt, _ in changed_body_records
            ):
                hit = True
        if hit:
            issues.append(
                GuardIssue(
                    code="OUT_OF_APPROVAL_SCOPE",
                    path=rel_path,
                    message=f"維持対象として宣言された仕様 '{item}' が同一ファイル内で変更されています。",
                )
            )

    # 2. 複数 SPEC-XXX を含むファイルで承認外 SPEC-XXX を変更した場合
    approved_spec_ids = {
        m.group(1)
        for e in spec_entries
        for m in SPEC_ID_ANY_RE.finditer(e.spec_id)
    }
    if len(all_head_specs) > 1 and approved_spec_ids:
        for sid in sorted(touched_spec_ids - approved_spec_ids):
            issues.append(
                GuardIssue(
                    code="OUT_OF_APPROVAL_SCOPE",
                    path=rel_path,
                    message=f"承認対象外の仕様ID '{sid}' が同一ファイル内で変更されています。",
                )
            )

    # 3. target_check_ids が指定されている場合、範囲外の CHK-XXX 変更を検出
    approved_chks = {cid.strip() for e in spec_entries for cid in e.target_check_ids if cid.strip()} | {
        m.group(1) for e in spec_entries for m in CHK_ID_ANY_RE.finditer(e.spec_id)
    }
    if approved_chks:
        for cid in sorted(touched_check_ids - approved_chks):
            issues.append(
                GuardIssue(
                    code="OUT_OF_APPROVAL_SCOPE",
                    path=rel_path,
                    message=f"承認対象外のチェックID '{cid}' が同一ファイル内で変更されています（許可: {sorted(approved_chks)}）。",
                )
            )

    # 4. target_sections が指定されている場合、範囲外セクションの変更を検出
    approved_secs = [sec.strip().lower() for e in spec_entries for sec in e.target_sections if sec.strip()]
    if approved_secs:
        for ln, _, headings in changed_body_records:
            if not any(sec in h.lower() for h in headings for sec in approved_secs):
                issues.append(
                    GuardIssue(
                        code="OUT_OF_APPROVAL_SCOPE",
                        path=rel_path,
                        message=f"承認対象外セクションが同一ファイル内で変更されています（行 {ln}）。",
                    )
                )
                break

    return issues


def _inspect_spec_attribution(
    repo_root: Path,
    rel_path: str,
    op_code: str,
    profile: ProjectProfile,
    *,
    head_ref: str | None = None,
) -> list[GuardIssue]:
    """変更された正式仕様ファイルに変更者・承認記録メタデータが記載されているか検査する。"""
    specs_prefix = normalize_rel_path(profile.paths.specs_dir).rstrip("/") + "/"
    if op_code == "D" or not profile.approval_guard.require_spec_attribution_on_modify:
        return []
    if not (rel_path.startswith(specs_prefix) and rel_path.endswith(".md")):
        return []

    content = _read_new_file_text(repo_root, rel_path, head_ref)
    if content is None:
        return []

    raw_fm, err = _split_frontmatter_quick(content)
    if err or raw_fm is None:
        return [GuardIssue(code="MISSING_SPEC_ATTRIBUTION", path=rel_path, message=err or "frontmatter 不正")]

    try:
        fm = SpecFrontmatter.model_validate(raw_fm)
    except Exception as exc:  # noqa: BLE001
        return [GuardIssue(code="MISSING_SPEC_ATTRIBUTION", path=rel_path, message=f"frontmatter スキーマ不正: {exc}")]

    missing: list[str] = []
    for key, val in (
        ("last_modified_by", fm.last_modified_by),
        ("last_modified_at", fm.last_modified_at),
        ("approval_ref", fm.approval_ref or fm.approved_by),
        ("modified_by_tool", fm.modified_by_tool),
        ("last_change_id", fm.last_change_id),
    ):
        if not val or val.strip().lower() in PLACEHOLDER_VALUES:
            missing.append(key)

    if missing:
        return [
            GuardIssue(
                code="MISSING_SPEC_ATTRIBUTION",
                path=rel_path,
                message=f"仕様変更時の必須変更者メタデータが不足しています: {', '.join(missing)}",
            )
        ]
    return []


def _find_matching_approval_record(
    repo_root: Path,
    profile: ProjectProfile,
    change_id: str | None = None,
    *,
    base_ref: str | None = None,
) -> tuple[ApprovalRecord | None, Path | None, list[GuardIssue]]:
    """指定変更IDまたはアクティブな変更ディレクトリから承認記録を読み込む。

    Why:
        change_id 未指定時（特に CI 上の PR 検証）に、過去のマージ済み変更の未アーカイブ
        `approval.json` を誤って再利用しないよう、`base_ref` 時点で既に同一内容で存在していた
        古い承認記録を除外する。
    """
    changes_root = repo_root / normalize_rel_path(profile.paths.changes_dir)
    filename = profile.approval_guard.approval_record_filename
    candidates: list[Path] = []

    if change_id:
        direct = approval_file_path(repo_root, change_id, profile)
        if direct.is_file():
            candidates.append(direct)
        else:
            candidates.extend(sorted((changes_root / "archive").glob(f"*-{change_id}/{filename}")))
    elif changes_root.is_dir():
        base_sha: str | None = None
        if base_ref:
            try:
                base_sha = resolve_commit(repo_root, base_ref)
            except Exception:  # noqa: BLE001
                base_sha = None
        for path in sorted(changes_root.glob(f"*/{filename}")):
            if path.parent.name == "archive":
                continue
            if base_ref:
                rel = path.relative_to(repo_root).as_posix()
                try:
                    at_base = read_file_at_ref(repo_root, base_ref, rel)
                except Exception:  # noqa: BLE001
                    at_base = None
                if at_base is not None:
                    try:
                        curr_raw = path.read_text(encoding="utf-8")
                        rec_base_commit = json.loads(curr_raw).get("base_commit")
                    except Exception:  # noqa: BLE001
                        curr_raw = ""
                        rec_base_commit = None
                    # 基準ブランチ時点から変化がない古い未アーカイブ approval.json は再利用させない
                    if curr_raw == at_base and (not base_sha or rec_base_commit != base_sha):
                        continue
            candidates.append(path)
        if not candidates and not base_ref:
            head = get_head_commit(repo_root)
            arch_dir = changes_root / "archive"
            if head and arch_dir.is_dir():
                for path in sorted(arch_dir.glob(f"*/{filename}")):
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                        if data.get("base_commit") == head:
                            candidates.append(path)
                    except Exception:  # noqa: BLE001
                        continue

    if not candidates:
        return None, None, []

    chosen = max(candidates, key=lambda p: p.stat().st_mtime)
    try:
        record = ApprovalRecord.model_validate(json.loads(chosen.read_text(encoding="utf-8")))
    except Exception as exc:  # noqa: BLE001
        return None, chosen, [
            GuardIssue(
                code="APPROVAL_TAMPERED",
                path=chosen.relative_to(repo_root).as_posix(),
                message=f"approval.json のスキーマが不正です: {exc}",
            )
        ]
    return record, chosen, []


def _operation_matches(op_code: str, expected_op: str) -> bool:
    return {"A": "add", "M": "modify", "D": "delete", "R": "rename"}.get(op_code, "modify") == expected_op


def _missing_writes(
    root: Path, record: ApprovalRecord, profile: ProjectProfile, changed: list[str], *, working_tree: bool
) -> list[GuardIssue]:
    issues: list[GuardIssue] = []
    proposed = {normalize_rel_path(item.path) for item in record.spec_changes}
    proposed.update(normalize_rel_path(item.path) for item in record.test_changes)
    proposed.update(
        normalize_rel_path(path) for path in record.allowed_extra_paths
        if not any(c in path for c in "*?[") and classify_protected_path(path, profile) in ("spec", "test")
    )
    for path in sorted(proposed.intersection(record.approved_paths)):
        if path in changed:
            if not working_tree:
                continue
            target = ensure_within_repo(root, path)
            current = sha256_file(target) if target.is_file() else None
            if current != record.protected_baseline_hashes.get(path):
                continue
        issues.append(GuardIssue(
            code="APPROVED_CHANGE_NOT_APPLIED", path=path,
            message="承認した仕様・テストの変更が反映されていません。",
        ))
    return issues


# === メイン検証エントリ ===


def check_protected_changes(
    repo_root: Path,
    *,
    require_applied: bool = False,
    change_id: str | None = None,
    base_ref: str | None = None,
    head_ref: str | None = None,
    ci_mode: bool = False,
    require_authentic_approval: bool = False,
    pr_approved_by: str | None = None,
) -> GuardCheckResult:
    """Git 差分と承認記録を照合し、未承認または範囲外の保護対象変更を検出する。"""
    current_profile = load_project_profile(repo_root)
    head_tamper_issues: list[GuardIssue] = []
    if head_ref:
        head_prof, head_err = _load_profile_at_ref(repo_root, head_ref)
        if head_err:
            head_tamper_issues.append(GuardIssue(code="GUARD_DISABLED", path="harness.yaml", message=head_err))
        elif head_prof is not None:
            current_profile = head_prof
        elif (repo_root / "harness.yaml").is_file() or (repo_root / ".harness" / "profile.yaml").is_file():
            head_tamper_issues.append(
                GuardIssue(
                    code="GUARD_DISABLED",
                    path="harness.yaml",
                    message=f"比較対象 '{head_ref}' 上でプロファイルが削除されています。",
                )
            )

    record, record_path, load_issues = _find_matching_approval_record(
        repo_root, current_profile, change_id=change_id, base_ref=base_ref
    )
    trust_base_ref = base_ref or (record.base_commit if record else None) or get_head_commit(repo_root)
    base_profile, _ = _load_profile_at_ref(repo_root, trust_base_ref)
    profile = _merge_effective_profile(base_profile, current_profile)
    pre_issues = [
        *head_tamper_issues,
        *(_inspect_profile_tampering(base_profile, current_profile) if base_profile is not None else []),
    ]

    if not profile.approval_guard.enabled and not pre_issues and not require_applied:
        return GuardCheckResult(ok=True)

    if profile.approval_guard.require_git_user_name and not (base_ref and head_ref) and not ci_mode:
        try:
            collect_git_attribution(repo_root)
        except ValueError as exc:
            return GuardCheckResult(
                ok=False,
                issues=[GuardIssue(code="MISSING_GIT_USER_NAME", path=".git/config", message=str(exc))],
            )

    if load_issues:
        return GuardCheckResult(
            ok=False,
            issues=[*pre_issues, *load_issues],
            approval_record_path=record_path.relative_to(repo_root).as_posix() if record_path else None,
        )

    effective_base = base_ref or (record.base_commit if record else None)
    try:
        for ref in filter(None, (effective_base, head_ref)):
            resolve_tree(repo_root, ref)
        changed_entries, diff_text = collect_changed_entries(
            repo_root, base_commit=effective_base, head_ref=head_ref
        )
    except Exception as exc:  # noqa: BLE001
        return GuardCheckResult(
            ok=False,
            issues=[*pre_issues, GuardIssue(code="GIT_DIFF_BLOCKED", path=".", message=str(exc))],
        )

    diff_by_file = split_diff_by_file(diff_text)
    protected_changes = [
        rel_path
        for rel_path in sorted(changed_entries)
        if classify_protected_path(rel_path, profile) in ("spec", "test", "screenshot", "gate", "guard")
    ]

    if require_applied:
        if record is None or record.change_id != change_id:
            pre_issues.append(GuardIssue(code="MISSING_APPROVAL", path=".", message="承認記録がありません。"))
        else:
            pre_issues.extend(_missing_writes(repo_root, record, profile, protected_changes, working_tree=not head_ref))
            if not protected_changes:
                pre_issues.extend(verify_approval_record_integrity(record, profile))

    if not protected_changes:
        return GuardCheckResult(
            ok=len(pre_issues) == 0,
            checked_paths=sorted(changed_entries),
            protected_changes=[],
            issues=pre_issues,
            approval_record_path=record_path.relative_to(repo_root).as_posix() if record_path else None,
        )

    issues: list[GuardIssue] = list(pre_issues)
    warnings: list[str] = []
    if record is None:
        for rel_path in protected_changes:
            cat = classify_protected_path(rel_path, profile)
            code = "UNAPPROVED_SCREENSHOT_CHANGE" if cat == "screenshot" else "UNAPPROVED_PROTECTED_CHANGE"
            issues.append(
                GuardIssue(
                    code=code,
                    path=rel_path,
                    message=f"承認記録（approval.json）が存在しない状態で保護対象（区分: {cat}）が変更されています。",
                )
            )
        return GuardCheckResult(
            ok=False,
            checked_paths=sorted(changed_entries),
            protected_changes=protected_changes,
            issues=issues,
            authenticity_status="unverified_blocked",
        )

    issues.extend(verify_approval_record_integrity(record, profile))

    # CI モードで base_ref が明示されている場合、record.base_commit が基準外コミットへずらされていないか確認
    if ci_mode and base_ref and record.base_commit:
        try:
            base_sha = resolve_commit(repo_root, base_ref)
            rec_sha = resolve_commit(repo_root, record.base_commit)
            if rec_sha != base_sha and not is_ancestor(repo_root, rec_sha, base_sha):
                warnings.append(
                    f"approval.json の base_commit ({rec_sha[:10]}) が基準ブランチ ({base_sha[:10]}) より進んでいます。"
                    " CI は信頼された基準ブランチ差分全体で検査しています。"
                )
        except Exception:  # noqa: BLE001
            pass

    # 内容ハッシュ整合性とは別に、人間承認の真正性（OpenSSH 署名 / 信頼された CI PR 承認）を評価
    authenticity_status = "unverified_local_claim"
    sig_ok = False
    sig_msg = ""
    if record_path is not None:
        sig_ok, sig_msg, _ = verify_approval_signature(record_path, record)

    if sig_ok:
        authenticity_status = "ssh_signature_verified"
    elif (
        ci_mode
        and pr_approved_by
        and pr_approved_by.strip()
        and not is_forbidden_approver(pr_approved_by, record, profile)
    ):
        authenticity_status = "trusted_ci_verified"
    else:
        authenticity_status = "unverified_local_claim"

    if profile.approval_guard.require_signed_approval and authenticity_status != "ssh_signature_verified":
        issues.append(
            GuardIssue(
                code="APPROVAL_SIGNATURE_REQUIRED",
                path=record_path.relative_to(repo_root).as_posix() if record_path else "approval.json",
                message=f"署名付き承認が必須ですが検証できませんでした: {sig_msg}",
            )
        )
    elif (
        require_authentic_approval or (ci_mode and profile.approval_guard.require_authentic_approval_in_ci)
    ) and authenticity_status == "unverified_local_claim":
        issues.append(
            GuardIssue(
                code="UNVERIFIED_APPROVAL_AUTHENTICITY",
                path=record_path.relative_to(repo_root).as_posix() if record_path else "approval.json",
                message=(
                    "approval.json の内容ハッシュは一致していますが、ローカル記録のみのため人間承認の真正性を証明できません。"
                    "OpenSSH 署名（GUARDED_HARNESS_TRUST_DIR）または信頼された CI 上の人間 PR 承認（--pr-approved-by）が必要です。"
                ),
            )
        )
    elif authenticity_status == "unverified_local_claim":
        warnings.append(
            "内容整合性ハッシュのみ一致（unverified_local_claim）: ローカル同一 OS 権限では本人証明にならないため、"
            "最終承認は保護ブランチ + CI + PR レビューまたは OpenSSH 署名で担保してください。"
        )

    spec_map_multi: dict[str, list[ApprovalSpecChange]] = {}
    for s_entry in record.spec_changes:
        spec_map_multi.setdefault(normalize_rel_path(s_entry.path), []).append(s_entry)

    test_map_multi: dict[str, list[ApprovalTestChange]] = {}
    for entry in record.test_changes:
        test_map_multi.setdefault(normalize_rel_path(entry.path), []).append(entry)

    for rel_path in protected_changes:
        op_code = changed_entries[rel_path]
        cat = classify_protected_path(rel_path, profile)
        diff_lines = diff_by_file.get(rel_path, [])

        # 部分承認で明示拒否されたパスへの変更は即時ブロック
        if matches_any_glob(rel_path, record.rejected_paths):
            issues.append(
                GuardIssue(
                    code="OUT_OF_APPROVAL_SCOPE",
                    path=rel_path,
                    message=f"部分承認で除外された保護対象パス（区分: {cat}）が変更されています。",
                )
            )
            continue

        if not matches_any_glob(rel_path, record.approved_paths):
            code = "UNAPPROVED_SCREENSHOT_CHANGE" if cat == "screenshot" else "OUT_OF_APPROVAL_SCOPE"
            issues.append(
                GuardIssue(
                    code=code,
                    path=rel_path,
                    message=f"承認済み変更範囲外の保護対象ファイル（区分: {cat}）が変更されています。",
                )
            )
            continue

        if cat == "spec":
            spec_entries = spec_map_multi.get(rel_path, [])
            if spec_entries and not any(_operation_matches(op_code, se.operation) for se in spec_entries):
                expected_ops = ", ".join(se.operation for se in spec_entries)
                issues.append(
                    GuardIssue(
                        code="OUT_OF_APPROVAL_SCOPE",
                        path=rel_path,
                        message=f"承認された仕様変更種別 ({expected_ops}) と実際の変更 ({op_code}) が一致しません。",
                    )
                )
            issues.extend(
                _inspect_spec_scope(
                    repo_root,
                    rel_path,
                    diff_lines,
                    op_code,
                    spec_entries,
                    base_ref=effective_base,
                    head_ref=head_ref,
                )
            )
            issues.extend(_inspect_spec_attribution(repo_root, rel_path, op_code, profile, head_ref=head_ref))

        elif cat == "test":
            test_entries = test_map_multi.get(rel_path, [])
            if test_entries and not any(_operation_matches(op_code, te.operation) for te in test_entries):
                expected_ops = ", ".join(te.operation for te in test_entries)
                issues.append(
                    GuardIssue(
                        code="OUT_OF_APPROVAL_SCOPE",
                        path=rel_path,
                        message=f"承認されたテスト変更種別 ({expected_ops}) と実際の変更 ({op_code}) が一致しません。",
                    )
                )
            issues.extend(
                _inspect_test_diff_lines(
                    repo_root,
                    rel_path,
                    diff_lines,
                    op_code,
                    test_entries,
                    base_ref=effective_base,
                )
            )

        elif cat == "gate":
            issues.extend(_inspect_quality_gate_diff(rel_path, diff_lines))

    return GuardCheckResult(
        ok=len(issues) == 0,
        checked_paths=sorted(changed_entries),
        protected_changes=protected_changes,
        issues=issues,
        approval_record_path=record_path.relative_to(repo_root).as_posix() if record_path else None,
        authenticity_status=authenticity_status,
        warnings=warnings,
    )
