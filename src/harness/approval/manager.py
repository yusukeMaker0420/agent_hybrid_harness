"""事前一括承認・部分承認・追加承認およびハッシュ固定管理モジュール。

@file src/harness/approval/manager.py
@description 仕様・テスト・正式スクリーンショット・品質ゲート等の変更提案を
    スナップショット化し、人間の明示承認後に proposal_hash / scope_hash / approval_digest を
    固定する。AI自己承認・サブエージェント承認・改ざんを機械的に拒否する。

Why:
    要件16・17に基づき、「最初の依頼を詳細変更承認とみなさない」「承認後は範囲内を自律実行し、
    範囲外判明時のみ追加承認を求める」「承認後の提案改変やAI自己承認を検出する」仕組みを
    技術非依存の Core ロジックとして実装するため。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from harness.core.config import load_project_profile
from harness.core.git_ops import collect_git_attribution, get_head_commit, list_working_dirty_paths
from harness.core.models import (
    ApprovalRecord,
    ApprovalRevision,
    ApprovalScreenshotChange,
    ApprovalSpecChange,
    ApprovalTestChange,
    ProjectProfile,
)
from harness.core.paths import ensure_within_repo, matches_any_glob, normalize_rel_path, sha256_file

CHANGE_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
AGENT_ROLE_IDS = {
    "orchestrator",
    "spec-agent",
    "planner",
    "test-agent",
    "developer",
    "reviewer",
    "acceptance-agent",
    "documentation-agent",
    "recovery-agent",
    "coordinator",
    "developer-name",
}


# === パス・ハッシュ計算 ===


def canonical_sha256(payload: Any) -> str:
    """JSON をキーソート・空白除去して決定的な SHA-256 ダイジェストを返す。"""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_change_id(change_id: str) -> str:
    """変更IDにパストラバーサルや不正文字が含まれないことを検証する。"""
    if not CHANGE_ID_RE.fullmatch(change_id):
        raise ValueError(
            f"INVALID_CHANGE_ID: change_id '{change_id}' は英小文字・数字・ハイフンのみ使用できます。"
        )
    return change_id


def approval_file_path(repo_root: Path, change_id: str, profile: ProjectProfile | None = None) -> Path:
    """変更IDに対応する `approval.json` の安全なリポジトリ内パスを返す。"""
    validate_change_id(change_id)
    prof = profile or load_project_profile(repo_root)
    rel = f"{normalize_rel_path(prof.paths.changes_dir)}/{change_id}/{prof.approval_guard.approval_record_filename}"
    return ensure_within_repo(repo_root, rel, forbid_symlinks=True)


def compute_proposal_hash(record: ApprovalRecord) -> str:
    """承認対象の変更提案（仕様・テスト・スクリーンショット・追加パス）のハッシュを計算する。"""
    return canonical_sha256(
        {
            "change_id": record.change_id,
            "spec_changes": [item.model_dump() for item in record.spec_changes],
            "test_changes": [item.model_dump() for item in record.test_changes],
            "screenshot_changes": [item.model_dump() for item in record.screenshot_changes],
            "allowed_extra_paths": sorted(set(normalize_rel_path(p) for p in record.allowed_extra_paths)),
        }
    )


def compute_scope_hash(record: ApprovalRecord) -> str:
    """承認後に固定する許可範囲・拒否範囲・承認者情報のハッシュを計算する。"""
    return canonical_sha256(
        {
            "proposal_hash": record.proposal_hash,
            "approved_paths": sorted(set(record.approved_paths)),
            "rejected_paths": sorted(set(record.rejected_paths)),
            "approver": record.approver,
            "approval_source": record.approval_source,
            "approved_at": record.approved_at,
            "revisions_count": len(record.revisions),
        }
    )


def compute_approval_digest(record: ApprovalRecord) -> str:
    """承認レコード全体の改ざん検証ダイジェストを計算する。"""
    return canonical_sha256(
        {
            "change_id": record.change_id,
            "status": record.status,
            "base_commit": record.base_commit,
            "proposal_hash": record.proposal_hash,
            "scope_hash": record.scope_hash,
        }
    )


def is_forbidden_approver(approver: str, record: ApprovalRecord, profile: ProjectProfile) -> bool:
    """AI自己承認・サブエージェント識別子・空文字を拒否判定する。"""
    norm = approver.strip().lower()
    if not norm:
        return True
    forbidden = {name.strip().lower() for name in profile.approval_guard.forbidden_approver_names}
    forbidden.update(AGENT_ROLE_IDS)
    forbidden.add(record.attribution.ai_tool.strip().lower())
    if norm in forbidden:
        return True
    tokens = set(re.split(r"[\s_\-]+", norm))
    return bool(tokens & {"ai", "agent", "subagent", "bot", "assistant", "auto"})


def _collect_protected_baseline_hashes(repo_root: Path, profile: ProjectProfile) -> dict[str, str]:
    """保護対象ファイル（生成物・依存キャッシュ除外）のベースライン SHA-256 を収集する。"""
    pp = profile.protected_paths
    all_protected = [*pp.specs, *pp.contracts, *pp.tests, *pp.screenshots, *pp.gates_and_runners, *pp.guard_system]
    ignored_prefixes = (".git/", ".venv/", "node_modules/", ".pytest_cache/", "__pycache__/", "dist/", "build/")
    hashes: dict[str, str] = {}
    for path in sorted(repo_root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(repo_root).as_posix()
        if rel.startswith(ignored_prefixes):
            continue
        if matches_any_glob(rel, pp.generated_excluded):
            continue
        if matches_any_glob(rel, all_protected):
            hashes[rel] = sha256_file(path)
    return hashes


# === スナップショット・承認・部分承認・追加承認 ===


def snapshot_baseline(
    repo_root: Path,
    change_id: str,
    *,
    ai_tool: str = "generic",
    issue_or_request: str = "",
    spec_changes: list[ApprovalSpecChange] | None = None,
    test_changes: list[ApprovalTestChange] | None = None,
    screenshot_changes: list[ApprovalScreenshotChange] | None = None,
    allowed_extra_paths: list[str] | None = None,
    change_reason: str = "",
    affected_spec_ids: list[str] | None = None,
    affected_tests: list[str] | None = None,
    related_issue_or_pr: str = "",
) -> tuple[ApprovalRecord, Path]:
    """作業開始前の基準コミット・保護対象ベースラインハッシュ・変更提案を記録する。"""
    validate_change_id(change_id)
    profile = load_project_profile(repo_root)
    attribution = collect_git_attribution(repo_root, ai_tool=ai_tool, issue_or_request=issue_or_request)
    base_commit = get_head_commit(repo_root)
    dirty_paths = list_working_dirty_paths(repo_root)
    baseline_hashes = _collect_protected_baseline_hashes(repo_root, profile)

    spec_list = spec_changes or []
    test_list = test_changes or []
    shot_list = screenshot_changes or []
    extra_list = sorted(set(normalize_rel_path(p) for p in (allowed_extra_paths or [])))

    derived_spec_ids = sorted(
        {
            *(affected_spec_ids or []),
            *(s.spec_id for s in spec_list if s.spec_id),
            *(t.spec_id for t in test_list if t.spec_id),
        }
    )
    derived_tests = sorted(
        {
            *(affected_tests or []),
            *(t.test_id for t in test_list if t.test_id),
        }
    )

    record = ApprovalRecord(
        change_id=change_id,
        status="pending_approval",
        base_commit=base_commit,
        dirty_files_at_start=dirty_paths,
        protected_baseline_hashes=baseline_hashes,
        attribution=attribution,
        spec_changes=spec_list,
        test_changes=test_list,
        screenshot_changes=shot_list,
        allowed_extra_paths=extra_list,
        approved_paths=[],
        rejected_paths=[],
        change_reason=change_reason or issue_or_request,
        affected_spec_ids=derived_spec_ids,
        affected_tests=derived_tests,
        related_issue_or_pr=related_issue_or_pr or issue_or_request,
    )
    record.proposal_hash = compute_proposal_hash(record)
    record.approval_digest = compute_approval_digest(record)

    out_path = approval_file_path(repo_root, change_id, profile)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return record, out_path


def _proposed_paths(record: ApprovalRecord) -> list[str]:
    return sorted(
        {
            *(normalize_rel_path(s.path) for s in record.spec_changes),
            *(normalize_rel_path(t.path) for t in record.test_changes),
            *(normalize_rel_path(sc.path) for sc in record.screenshot_changes),
            *(normalize_rel_path(p) for p in record.allowed_extra_paths),
        }
    )


def record_approval(
    repo_root: Path,
    change_id: str,
    approver: str,
    *,
    approval_source: Literal["human_chat_explicit", "human_cli", "human_pr_review"] = "human_cli",
    approval_note: str = "",
    approved_at: str | None = None,
    partial_paths: list[str] | None = None,
    expected_proposal_hash: str | None = None,
    signer: str | None = None,
) -> tuple[ApprovalRecord, Path]:
    """人間の明示的な一括承認（または部分承認）を記録し、承認範囲とハッシュを固定する。

    Args:
        partial_paths: 指定された場合、提案パスのうちそのサブセットのみ承認し、残りを rejected_paths とする。
    """
    profile = load_project_profile(repo_root)
    path = approval_file_path(repo_root, change_id, profile)
    if not path.is_file():
        raise FileNotFoundError(f"承認前の提案スナップショットが存在しません: {path}")

    record = ApprovalRecord.model_validate(json.loads(path.read_text(encoding="utf-8")))
    if expected_proposal_hash is not None and record.proposal_hash != expected_proposal_hash:
        raise ValueError("確認中に提案が変更されました。再確認してください。")
    if record.proposal_hash != compute_proposal_hash(record):
        raise ValueError("APPROVAL_TAMPERED: 承認前に提案内容ハッシュが改変されています。")

    if profile.approval_guard.forbid_self_approval and is_forbidden_approver(approver, record, profile):
        raise ValueError(
            f"SELF_APPROVAL_FORBIDDEN: 承認者 '{approver}' は AI / エージェント識別子または不正値のため承認できません。"
        )

    changes_dir = normalize_rel_path(profile.paths.changes_dir)
    proposed = _proposed_paths(record)
    change_meta_globs = [
        f"{changes_dir}/{change_id}/**",
        f"{changes_dir}/archive/*-{change_id}/**",
    ]

    if partial_paths is not None:
        selected = {normalize_rel_path(p) for p in partial_paths}
        unknown = selected - set(proposed)
        if unknown:
            raise ValueError(
                f"INVALID_PARTIAL_APPROVAL: 提案に含まれないパスは部分承認できません: {sorted(unknown)}"
            )
        approved_list = sorted(selected | set(change_meta_globs))
        rejected_list = sorted(set(proposed) - selected)
        status: Literal["approved", "partially_approved"] = (
            "partially_approved" if rejected_list else "approved"
        )
    else:
        approved_list = sorted(set(proposed) | set(change_meta_globs))
        rejected_list = []
        status = "approved"

    timestamp = approved_at or datetime.now().astimezone().isoformat(timespec="seconds")
    record.status = status
    record.approver = approver.strip()
    record.approval_source = approval_source
    record.approved_at = timestamp
    record.approval_note = approval_note.strip()
    if signer is not None:
        record.signer = signer.strip() or None
    # ローカル記録のみでは内容整合性ハッシュの固定に留まり、人間承認の暗号的証明にはならない
    record.authenticity_level = "unverified_local_claim"
    record.authenticity_note = "content_hash_only_not_human_identity_proof"
    record.approved_paths = approved_list
    record.rejected_paths = rejected_list
    record.scope_hash = compute_scope_hash(record)
    record.revisions.append(
        ApprovalRevision(
            revision=len(record.revisions) + 1,
            approver=record.approver,
            approval_source=approval_source,
            approved_at=timestamp,
            added_paths=approved_list,
            note=record.approval_note,
            scope_hash=record.scope_hash,
        )
    )
    # revisions 追加後の件数を含めて最終ダイジェストを固定
    record.scope_hash = compute_scope_hash(record)
    record.revisions[-1].scope_hash = record.scope_hash
    record.approval_digest = compute_approval_digest(record)

    path.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return record, path


def record_additional_approval(
    repo_root: Path,
    change_id: str,
    approver: str,
    *,
    added_spec_changes: list[ApprovalSpecChange] | None = None,
    added_test_changes: list[ApprovalTestChange] | None = None,
    added_screenshot_changes: list[ApprovalScreenshotChange] | None = None,
    added_extra_paths: list[str] | None = None,
    approval_source: Literal["human_chat_explicit", "human_cli", "human_pr_review"] = "human_cli",
    approval_note: str = "",
    signer: str | None = None,
) -> tuple[ApprovalRecord, Path]:
    """実装中に判明した追加影響範囲について、既存承認を壊さず追加承認を記録する。"""
    profile = load_project_profile(repo_root)
    path = approval_file_path(repo_root, change_id, profile)
    if not path.is_file():
        raise FileNotFoundError(f"既存の承認記録が見つかりません: {path}")

    record = ApprovalRecord.model_validate(json.loads(path.read_text(encoding="utf-8")))
    if record.status not in ("approved", "partially_approved"):
        raise ValueError(f"追加承認には既存承認が必要です（現在状態: {record.status}）。")
    if record.proposal_hash != compute_proposal_hash(record) or record.scope_hash != compute_scope_hash(record):
        raise ValueError("APPROVAL_TAMPERED: 既存の承認記録が改ざんされているため追加承認できません。")
    if profile.approval_guard.forbid_self_approval and is_forbidden_approver(approver, record, profile):
        raise ValueError(f"SELF_APPROVAL_FORBIDDEN: 承認者 '{approver}' は承認できません。")

    new_paths: list[str] = []
    for spec in added_spec_changes or []:
        record.spec_changes.append(spec)
        new_paths.append(normalize_rel_path(spec.path))
        if spec.spec_id and spec.spec_id not in record.affected_spec_ids:
            record.affected_spec_ids.append(spec.spec_id)
    for test in added_test_changes or []:
        record.test_changes.append(test)
        new_paths.append(normalize_rel_path(test.path))
        if test.test_id and test.test_id not in record.affected_tests:
            record.affected_tests.append(test.test_id)
    for shot in added_screenshot_changes or []:
        record.screenshot_changes.append(shot)
        new_paths.append(normalize_rel_path(shot.path))
    for extra in added_extra_paths or []:
        norm = normalize_rel_path(extra)
        if norm not in record.allowed_extra_paths:
            record.allowed_extra_paths.append(norm)
        new_paths.append(norm)

    if not new_paths:
        raise ValueError("追加承認対象のパスまたは変更項目が 1 件も指定されていません。")

    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    record.approved_paths = sorted(set(record.approved_paths) | set(new_paths))
    record.rejected_paths = sorted(set(record.rejected_paths) - set(new_paths))
    record.status = "partially_approved" if record.rejected_paths else "approved"
    record.approver = approver.strip()
    record.approval_source = approval_source
    record.approved_at = timestamp
    record.approval_note = approval_note.strip()
    record.signer = signer.strip() if signer else None
    record.authenticity_level = "unverified_local_claim"
    record.authenticity_note = "content_hash_only_not_human_identity_proof"
    record.proposal_hash = compute_proposal_hash(record)
    record.revisions.append(
        ApprovalRevision(
            revision=len(record.revisions) + 1,
            approver=record.approver,
            approval_source=approval_source,
            approved_at=timestamp,
            added_paths=sorted(set(new_paths)),
            note=record.approval_note,
            scope_hash="",
        )
    )
    record.scope_hash = compute_scope_hash(record)
    record.revisions[-1].scope_hash = record.scope_hash
    record.approval_digest = compute_approval_digest(record)

    path.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return record, path


# === OpenSSH 署名による承認真正性検証 ===


def verify_approval_signature(
    approval_path: Path,
    record: ApprovalRecord | None = None,
) -> tuple[bool, str, str | None]:
    """信頼環境で設定された OpenSSH allowed_signers を用いて approval.json の署名を検証する。

    Why:
        同一 OS ユーザー権限下のローカル環境では SHA-256 内容ハッシュを AI が再計算し得るため、
        エージェント書き込み不可領域の公開鍵台帳 (`GUARDED_HARNESS_TRUST_DIR/approval.allowed_signers`)
        と `approval.json.sig` を用いて、内容整合性とは独立に人間承認の真正性を検証する。
    """
    trust_dir = os.environ.get("GUARDED_HARNESS_TRUST_DIR")
    if not trust_dir:
        return False, "GUARDED_HARNESS_TRUST_DIR が未設定です。", None

    signers = Path(trust_dir).resolve() / "approval.allowed_signers"
    if not signers.is_file():
        return False, "approval.allowed_signers が存在しません。", None

    sig_file = approval_path.with_name(f"{approval_path.name}.sig")
    if not sig_file.is_file():
        return False, f"署名ファイルが存在しません: {sig_file.name}", None

    if record is None:
        record = ApprovalRecord.model_validate(json.loads(approval_path.read_text(encoding="utf-8")))

    signer = (record.signer or record.approver or "").strip()
    if not re.fullmatch(r"[\w.@-]+", signer):
        return False, f"OpenSSH 署名検証に使える署名者識別子ではありません: {signer!r}", None

    try:
        proc = subprocess.run(
            [
                "ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(signers),
                "-I",
                signer,
                "-n",
                "guarded-harness-approval",
                "-s",
                str(sig_file),
            ],
            capture_output=True,
            input=approval_path.read_bytes(),
            timeout=10,
            shell=False,
        )
    except OSError as exc:
        return False, f"ssh-keygen を実行できません: {exc}", None

    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        return False, f"OpenSSH 署名検証に失敗しました: {detail or 'signature mismatch'}", None

    return True, f"ssh_signature_verified:{signer}", signer
