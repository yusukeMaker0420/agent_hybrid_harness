"""4部構成レビュー用差分レポート生成モジュール。

@file src/harness/reporting/review_diff.py
@description 実際の Git 差分・承認記録・トレーサビリティ結果から、
    非エンジニアでも変更内容を確認できる 4 部構成（業務仕様 / データ・連携 / テスト / 技術詳細）の
    レビュー用差分 Markdown を機械生成する。
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from harness.approval.guard import classify_protected_path, split_diff_by_file
from harness.approval.manager import approval_file_path
from harness.core.config import load_project_profile
from harness.core.git_ops import collect_changed_entries
from harness.core.models import ApprovalRecord
from harness.core.paths import normalize_rel_path
from harness.validation.spec_sync import check_spec_sync
from harness.validation.traceability import compute_traceability

SPEC_ID_RE = re.compile(r"\b(SPEC-(?:[A-Z0-9]+-)*\d+)\b")
CHK_ID_RE = re.compile(r"\b(CHK-(?:[A-Z0-9]+-)*\d+)\b")
DATA_ID_RE = re.compile(r"\b(DATA-(?:[A-Z0-9]+-)*\d+)\b")
API_ID_RE = re.compile(r"\b(API-(?:[A-Z0-9]+-)*\d+)\b")
EXT_ID_RE = re.compile(r"\b(EXT-(?:[A-Z0-9]+-)*\d+)\b")
SCR_ID_RE = re.compile(r"\b(SCR-\d+)\b")


def _load_approval(repo_root: Path, change_id: str | None) -> ApprovalRecord | None:
    profile = load_project_profile(repo_root)
    if change_id:
        path = approval_file_path(repo_root, change_id, profile)
        if path.is_file():
            return ApprovalRecord.model_validate(json.loads(path.read_text(encoding="utf-8")))
        return None
    changes_dir = repo_root / normalize_rel_path(profile.paths.changes_dir)
    if not changes_dir.is_dir():
        return None
    candidates = sorted(
        changes_dir.glob(f"*/{profile.approval_guard.approval_record_filename}"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return None
    return ApprovalRecord.model_validate(json.loads(candidates[0].read_text(encoding="utf-8")))


def generate_review_diff(
    repo_root: Path,
    *,
    change_id: str | None = None,
    base_ref: str | None = None,
    head_ref: str | None = None,
    output_path: Path | None = None,
) -> tuple[Path, str]:
    """Git 差分・承認記録・トレーサビリティから4部構成レビュー用差分レポートを生成する。"""
    profile = load_project_profile(repo_root)
    entries, diff_text = collect_changed_entries(repo_root, base_commit=base_ref, head_ref=head_ref)
    per_file_diff = split_diff_by_file(diff_text)
    approval = _load_approval(repo_root, change_id)
    trace = compute_traceability(repo_root)
    spec_sync = check_spec_sync(repo_root, base_ref=base_ref, head_ref=head_ref)

    buckets: dict[str, list[tuple[str, str]]] = {
        "specs": [],
        "screens": [],
        "contracts": [],
        "tests": [],
        "screenshots": [],
        "implementation": [],
        "config": [],
    }
    specs_prefix = normalize_rel_path(profile.paths.specs_dir).rstrip("/") + "/"
    screens_prefix = normalize_rel_path(profile.paths.screens_dir).rstrip("/") + "/"
    src_prefixes = tuple(normalize_rel_path(s).rstrip("/") + "/" for s in profile.paths.source_roots)

    for rel, status in sorted(entries.items()):
        cat = classify_protected_path(rel, profile)
        if rel.startswith(specs_prefix):
            buckets["specs"].append((rel, status))
        elif rel.startswith(screens_prefix) and rel.endswith(".md"):
            buckets["screens"].append((rel, status))
        elif cat == "screenshot":
            buckets["screenshots"].append((rel, status))
        elif cat == "test":
            buckets["tests"].append((rel, status))
        elif cat == "spec":
            buckets["contracts"].append((rel, status))
        elif rel.startswith(src_prefixes):
            buckets["implementation"].append((rel, status))
        else:
            buckets["config"].append((rel, status))

    joined_diff = "\n".join(
        ln for lines in per_file_diff.values() for ln in lines if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
    )
    ids = {
        "spec": sorted(set(SPEC_ID_RE.findall(joined_diff))),
        "chk": sorted(set(CHK_ID_RE.findall(joined_diff))),
        "data": sorted(set(DATA_ID_RE.findall(joined_diff))),
        "api": sorted(set(API_ID_RE.findall(joined_diff))),
        "ext": sorted(set(EXT_ID_RE.findall(joined_diff))),
        "scr": sorted(set(SCR_ID_RE.findall(joined_diff))),
    }

    approver_disp = f"{approval.approver} ({approval.approved_at})" if (approval and approval.approver) else "未承認または承認不要変更"
    reason_disp = (
        approval.change_reason or approval.attribution.issue_or_request
        if approval and (approval.change_reason or approval.attribution.issue_or_request)
        else "（変更依頼またはコミットメッセージ参照）"
    )

    lines = [
        f"# レビュー用差分レポート{f' ({change_id})' if change_id else ''}",
        "",
        f"- 生成日時: `{datetime.now(UTC).isoformat()}`",
        f"- 比較対象: `{base_ref or 'HEAD'}..{head_ref or 'working-tree'}`",
        f"- 承認状態: `{approval.status if approval else 'N/A'}` / 承認者: `{approver_disp}`",
        "",
        "## 1. 業務仕様の差分",
        f"- 変更ファイル数: `{len(entries)}` 件（仕様: {len(buckets['specs'])} / 画面: {len(buckets['screens'])} / 画像: {len(buckets['screenshots'])} / 実装: {len(buckets['implementation'])}）",
        f"- 変更理由: {reason_disp}",
        f"- 影響仕様ID: {', '.join(ids['spec']) or '変更なし'}",
        f"- 影響チェックID: {', '.join(ids['chk']) or '変更なし'}",
        f"- 影響画面ID: {', '.join(ids['scr']) or '変更なし'}",
        "",
        "## 2. データ・API連携仕様の差分",
        f"- データ項目ID: {', '.join(ids['data']) or '変更なし'}",
        f"- API ID: {', '.join(ids['api']) or '変更なし'}",
        f"- 外部連携ID: {', '.join(ids['ext']) or '変更なし'}",
        f"- 契約・スキーマ変更ファイル: {', '.join(p for p, _ in buckets['contracts']) or '変更なし'}",
        "",
        "## 3. テストの差分",
        f"- 変更テストファイル: {', '.join(p for p, _ in buckets['tests']) or '変更なし'}",
        f"- 検出テスト数 / 実行結果数: `{len(trace.discovered_tests)}` / `{len(trace.executed_test_results)}`",
        f"- 未検証仕様数 / 未検証チェック数: `{trace.unverified_count}` / `{trace.unverified_checks_count}`",
        "",
        "## 4. 技術詳細",
        "- 変更ファイル一覧:",
    ]
    if entries:
        for path, status in sorted(entries.items()):
            lines.append(f"  - `[{status}]` `{path}`")
    else:
        lines.append("  - 差分なし")

    lines.extend(
        [
            "",
            "## 5. 仕様同期・テスト意味レビュー観点（自動抽出）",
            f"- 仕様同期ハードエラー: `{len(spec_sync.hard_errors)}` 件",
            f"- 仕様同期要レビュー候補: `{len(spec_sync.review_candidates)}` 件",
        ]
    )
    for finding in [*spec_sync.hard_errors, *spec_sync.review_candidates]:
        lines.append(f"  - `[{finding.code}]` `{finding.path}`: {finding.message}")

    content = "\n".join(lines) + "\n"
    if output_path is None:
        fname = f"review-diff-{change_id}.md" if change_id else "review-diff.md"
        output_path = repo_root / normalize_rel_path(profile.paths.artifacts_dir) / "reports" / fname
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8", newline="\n")
    return output_path, content
