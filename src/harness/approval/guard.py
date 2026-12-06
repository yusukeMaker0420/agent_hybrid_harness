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
)
from harness.core.config import load_project_profile
from harness.core.git_ops import (
    collect_changed_entries,
    collect_git_attribution,
    get_head_commit,
    resolve_tree,
)
from harness.core.models import (
    ApprovalRecord,
    ApprovalTestChange,
    ProjectProfile,
    SpecFrontmatter,
)
from harness.core.paths import matches_any_glob, normalize_rel_path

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
    re.compile(r"^\s*assert\s+True\s*$"),
    re.compile(r"\bAssert\.(?:Pass\s*\(|IsTrue\s*\(\s*true\s*\)|That\s*\(\s*true\b)"),
    re.compile(r"\bexpect\s*\(\s*true\s*\)\.(?:toBe|toEqual|toStrictEqual)\s*\(\s*true\s*\)"),
    re.compile(r"\bassert\.(?:ok|strictEqual|equal)\s*\(\s*true(?:\s*,\s*true)?\s*\)"),
    re.compile(r"\bassertTrue\s*\(\s*true\s*\)"),
]

ASSERT_LINE_PATTERNS = [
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

PY_TEST_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\(")
JS_TEST_DEF_RE = re.compile(r"""^\s*(?:it|test)\s*\(\s*["'`]([^"'`]+)["'`]""")
GO_TEST_DEF_RE = re.compile(r"^\s*func\s+(Test[A-Za-z0-9_]+)\s*\(")
CS_TEST_METHOD_DEF_RE = re.compile(
    r"(?:\[[^\]]+\]\s*)*(?:public|private|internal)\s+(?:IEnumerator|void|async\s+Task)\s+([A-Za-z_][A-Za-z0-9_]*)\s*\("
)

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

    @property
    def errors(self) -> list[str]:
        return [f"[{item.code}] {item.path}: {item.message}" for item in self.issues]


# === パス分類 ===


def classify_protected_path(rel_path: str, profile: ProjectProfile) -> ProtectedCategory | None:
    """ファイルパスを保護区分（generated / spec / test / screenshot / gate / guard / None）へ分類する。"""
    pp = profile.protected_paths
    if matches_any_glob(rel_path, pp.generated_excluded):
        return "generated"
    if matches_any_glob(rel_path, pp.screenshots):
        return "screenshot"
    if matches_any_glob(rel_path, pp.specs) or matches_any_glob(rel_path, pp.contracts):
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


def _extract_changed_new_lines(diff_lines: list[str]) -> set[int]:
    changed: set[int] = set()
    cur = 0
    in_hunk = False
    for line in diff_lines:
        match = HUNK_RANGE_RE.match(line)
        if match:
            cur = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            in_hunk = True
            if count == 0:
                changed.add(max(cur, 1))
            continue
        if not in_hunk:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            changed.add(cur)
            cur += 1
        elif line.startswith("-") and not line.startswith("---"):
            changed.add(max(cur, 1))
    return changed


def _find_modified_test_methods(repo_root: Path, rel_path: str, diff_lines: list[str]) -> list[str]:
    """変更行番号から変更されたテスト関数・テストケース名を抽出する。"""
    target = repo_root / rel_path
    if not target.is_file() or not diff_lines:
        return []
    changed_lines = _extract_changed_new_lines(diff_lines)
    if not changed_lines:
        return []

    text = target.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    touched: list[str] = []

    if rel_path.endswith(".py"):
        defs = [
            (idx, m.group(1))
            for idx, ln in enumerate(lines, start=1)
            if (m := PY_TEST_DEF_RE.match(ln))
        ]
        for i, (start_ln, name) in enumerate(defs):
            end_ln = (defs[i + 1][0] - 1) if i + 1 < len(defs) else len(lines)
            if any(start_ln <= cl <= end_ln for cl in changed_lines):
                touched.append(name)
    elif rel_path.endswith((".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx")):
        defs = [
            (idx, m.group(1))
            for idx, ln in enumerate(lines, start=1)
            if (m := JS_TEST_DEF_RE.match(ln))
        ]
        for i, (start_ln, name) in enumerate(defs):
            end_ln = (defs[i + 1][0] - 1) if i + 1 < len(defs) else len(lines)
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


def _is_assertion_line(line: str) -> bool:
    return any(pattern.search(line) for pattern in ASSERT_LINE_PATTERNS)


def _inspect_test_diff_lines(
    repo_root: Path,
    rel_path: str,
    diff_lines: list[str],
    op_code: str,
    approved_entries: list[ApprovalTestChange],
) -> list[GuardIssue]:
    """テストファイル差分から無効化・弱アサーション・アサーション削減・範囲外メソッド変更を検出する。"""
    issues: list[GuardIssue] = []
    added_lines = [ln[1:] for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++")]
    removed_lines = [ln[1:] for ln in diff_lines if ln.startswith("-") and not ln.startswith("---")]

    # メソッド単位の承認IDが明示されている場合、承認外のテスト関数変更を検出
    if op_code == "M" and approved_entries:
        specific_ids = {
            e.test_id.split("::")[-1].split(".")[-1].strip()
            for e in approved_entries
            if "::" in e.test_id or "." in e.test_id
        }
        if specific_ids:
            for method_name in _find_modified_test_methods(repo_root, rel_path, diff_lines):
                if method_name not in specific_ids:
                    issues.append(
                        GuardIssue(
                            code="OUT_OF_APPROVAL_SCOPE",
                            path=rel_path,
                            message=f"承認対象外のテストケース '{method_name}' が変更されています。",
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

    removed_asserts = sum(1 for ln in removed_lines if _is_assertion_line(ln))
    added_asserts = sum(1 for ln in added_lines if _is_assertion_line(ln))

    if op_code != "D" and removed_asserts > added_asserts:
        allow_reduction = any(
            e.operation in ("delete", "modify") and bool(e.after_condition or e.after_expectation)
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


def _inspect_spec_attribution(
    repo_root: Path,
    rel_path: str,
    op_code: str,
    profile: ProjectProfile,
) -> list[GuardIssue]:
    """変更された正式仕様ファイルに変更者・承認記録メタデータが記載されているか検査する。"""
    specs_prefix = normalize_rel_path(profile.paths.specs_dir).rstrip("/") + "/"
    if op_code == "D" or not profile.approval_guard.require_spec_attribution_on_modify:
        return []
    if not (rel_path.startswith(specs_prefix) and rel_path.endswith(".md")):
        return []

    target = repo_root / rel_path
    if not target.is_file():
        return []

    raw_fm, err = _split_frontmatter_quick(target.read_text(encoding="utf-8", errors="replace"))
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
) -> tuple[ApprovalRecord | None, Path | None, list[GuardIssue]]:
    """指定変更IDまたはアクティブな変更ディレクトリから承認記録を読み込む。"""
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
        for path in sorted(changes_root.glob(f"*/{filename}")):
            if path.parent.name != "archive":
                candidates.append(path)
        if not candidates:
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

    chosen = candidates[-1]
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


# === メイン検証エントリ ===


def check_protected_changes(
    repo_root: Path,
    *,
    change_id: str | None = None,
    base_ref: str | None = None,
    head_ref: str | None = None,
) -> GuardCheckResult:
    """Git 差分と承認記録を照合し、未承認または範囲外の保護対象変更を検出する。"""
    profile = load_project_profile(repo_root)
    if not profile.approval_guard.enabled:
        return GuardCheckResult(ok=True)

    if profile.approval_guard.require_git_user_name and not (base_ref and head_ref):
        try:
            collect_git_attribution(repo_root)
        except ValueError as exc:
            return GuardCheckResult(
                ok=False,
                issues=[GuardIssue(code="MISSING_GIT_USER_NAME", path=".git/config", message=str(exc))],
            )

    record, record_path, load_issues = _find_matching_approval_record(repo_root, profile, change_id=change_id)
    if load_issues:
        return GuardCheckResult(
            ok=False,
            issues=load_issues,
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
            issues=[GuardIssue(code="GIT_DIFF_BLOCKED", path=".", message=str(exc))],
        )

    diff_by_file = split_diff_by_file(diff_text)
    protected_changes = [
        rel_path
        for rel_path in sorted(changed_entries)
        if classify_protected_path(rel_path, profile) in ("spec", "test", "screenshot", "gate", "guard")
    ]

    if not protected_changes:
        return GuardCheckResult(
            ok=True,
            checked_paths=sorted(changed_entries),
            protected_changes=[],
            approval_record_path=record_path.relative_to(repo_root).as_posix() if record_path else None,
        )

    issues: list[GuardIssue] = []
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
        )

    issues.extend(verify_approval_record_integrity(record, profile))

    spec_map = {normalize_rel_path(s.path): s for s in record.spec_changes}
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
            spec_entry = spec_map.get(rel_path)
            if spec_entry and not _operation_matches(op_code, spec_entry.operation):
                issues.append(
                    GuardIssue(
                        code="OUT_OF_APPROVAL_SCOPE",
                        path=rel_path,
                        message=f"承認された仕様変更種別 ({spec_entry.operation}) と実際の変更 ({op_code}) が一致しません。",
                    )
                )
            issues.extend(_inspect_spec_attribution(repo_root, rel_path, op_code, profile))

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
            issues.extend(_inspect_test_diff_lines(repo_root, rel_path, diff_lines, op_code, test_entries))

        elif cat == "gate":
            issues.extend(_inspect_quality_gate_diff(rel_path, diff_lines))

    return GuardCheckResult(
        ok=len(issues) == 0,
        checked_paths=sorted(changed_entries),
        protected_changes=protected_changes,
        issues=issues,
        approval_record_path=record_path.relative_to(repo_root).as_posix() if record_path else None,
    )
