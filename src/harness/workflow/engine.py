"""決定ワークフロー・中断再開・任意署名検証エンジン。

@file src/harness/workflow/engine.py
@description 変更単位のワークフロー開始（ベースライン固定）、実装着手、検証実行、
    中断作業の状態確認と再開準備（resume）、および完了判定（finish）を管理する。

Why:
    要件13・17に基づき、ローカル開発での使いやすさ（ハッシュ固定モード）と、
    高信頼運用環境向けの OpenSSH 署名検証モード（`gates.require_signed_attestation: true` +
    `GUARDED_HARNESS_TRUST_DIR`）の双方をサポートしつつ、中断・再開時の基準コミット・
    差分・承認内容・完了工程の再検証を機械的に保証するため。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.approval.guard import check_protected_changes, classify_protected_path
from harness.approval.manager import canonical_sha256, validate_change_id
from harness.core.config import load_project_profile
from harness.core.git_ops import (
    collect_changed_entries,
    collect_git_attribution,
    get_head_commit,
    is_git_repo,
)
from harness.core.models import PhaseGateState, WorkflowRoute
from harness.core.paths import ensure_within_repo, normalize_rel_path
from harness.validation.quality_gate import (
    compute_workspace_fingerprint,
    latest_report_path,
    run_quality_gates,
    verify_report_freshness,
)
from harness.workflow.phase_gate import evaluate_phase_gate, state_file_path


def workflow_dir(repo_root: Path, change_id: str) -> Path:
    validate_change_id(change_id)
    profile = load_project_profile(repo_root)
    rel = f"{normalize_rel_path(profile.paths.artifacts_dir)}/workflows/{change_id}"
    return ensure_within_repo(repo_root, rel, forbid_symlinks=True)


def verify_ssh_attestation(path: Path, role: str) -> dict[str, Any]:
    """信頼環境で設定された OpenSSH allowed_signers により署名済み証跡 JSON を検証する。"""
    trust_dir = os.environ.get("GUARDED_HARNESS_TRUST_DIR")
    if not trust_dir:
        raise ValueError("GUARDED_HARNESS_TRUST_DIR が設定されていません。")
    signers = Path(trust_dir).resolve() / f"{role}.allowed_signers"
    if not signers.is_file():
        raise ValueError(f"役割 '{role}' 用の allowed_signers ファイルが存在しません。")
    data = path.read_bytes()
    statement = json.loads(data)
    signer = str(statement.get("signer", ""))
    if not re.fullmatch(r"[\w.@-]+", signer):
        raise ValueError(f"不正な署名者識別子です: {signer!r}")
    sig_file = path.with_suffix(".json.sig")
    proc = subprocess.run(
        ["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", signer, "-n", f"guarded-harness-{role}", "-s", str(sig_file)],
        capture_output=True,
        input=data,
        timeout=10,
        shell=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"OpenSSH 署名検証に失敗しました ({role})。")
    if not isinstance(statement, dict):
        raise ValueError(f"署名済み証跡 JSON がオブジェクトではありません ({role})。")
    return statement


def start_workflow(
    repo_root: Path,
    change_id: str,
    *,
    issue: str,
    mode: WorkflowRoute = "standard",
    planned_paths: list[str] | None = None,
) -> Path:
    """変更作業の開始時点（基準コミット・ワークツリー指紋・予定パス・フェーズ状態）を固定する。"""
    validate_change_id(change_id)
    if not issue.strip():
        raise ValueError("依頼概要または Issue 番号（issue）は必須です。")
    profile = load_project_profile(repo_root)
    wf_dir = workflow_dir(repo_root, change_id)
    baseline_path = wf_dir / "baseline.json"
    if baseline_path.is_file():
        raise FileExistsError(f"変更ID '{change_id}' のベースラインは既に存在します（resume を使用してください）。")

    planned: list[str] = []
    for raw in planned_paths or []:
        norm = normalize_rel_path(raw)
        ensure_within_repo(repo_root, norm, forbid_symlinks=True)
        planned.append(norm)
    planned = sorted(set(planned))

    base_commit = get_head_commit(repo_root) if is_git_repo(repo_root) else None
    attribution = (
        collect_git_attribution(repo_root, ai_tool="guarded-harness", issue_or_request=issue)
        if is_git_repo(repo_root)
        else None
    )
    fingerprint = compute_workspace_fingerprint(repo_root)

    payload = {
        "change_id": change_id,
        "issue": issue.strip(),
        "workflow": mode,
        "base_commit": base_commit,
        "workspace_fingerprint": fingerprint,
        "planned_paths": planned,
        "planned_protected_paths": [
            p for p in planned if classify_protected_path(p, profile) in ("spec", "test", "screenshot", "gate", "guard")
        ],
        "recorded_at": datetime.now(UTC).isoformat(),
        "attribution": attribution.model_dump() if attribution else None,
    }
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    # フェーズ状態の初期化
    sfile = state_file_path(repo_root, change_id)
    if not sfile.is_file():
        state = PhaseGateState(
            change_id=change_id,
            workflow=mode,
            current_phase="plan",
            completed_phases=[],
            base_commit=base_commit,
            max_repair_cycles=profile.gates.max_repair_cycles,
            max_same_issue_repairs=profile.gates.max_same_issue_repairs,
        )
        sfile.parent.mkdir(parents=True, exist_ok=True)
        sfile.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")

    return baseline_path


def inspect_resume_state(repo_root: Path, change_id: str) -> dict[str, Any]:
    """中断された作業の基準コミット・実差分・承認整合性・完了工程・最新検証鮮度を再検証する。"""
    validate_change_id(change_id)
    profile = load_project_profile(repo_root)
    wf_dir = workflow_dir(repo_root, change_id)
    baseline_path = wf_dir / "baseline.json"
    if not baseline_path.is_file():
        raise FileNotFoundError(f"変更ID '{change_id}' の開始ベースラインが見つかりません。")

    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    sfile = state_file_path(repo_root, change_id)
    state = PhaseGateState.model_validate(json.loads(sfile.read_text(encoding="utf-8"))) if sfile.is_file() else None

    current_head = get_head_commit(repo_root) if is_git_repo(repo_root) else None
    base_matches_head = baseline.get("base_commit") == current_head

    changed_paths: list[str] = []
    guard_ok = True
    guard_errors: list[str] = []
    if is_git_repo(repo_root):
        entries, _ = collect_changed_entries(repo_root, base_commit=baseline.get("base_commit"))
        changed_paths = sorted(entries.keys())
        gres = check_protected_changes(repo_root, change_id=change_id, base_ref=baseline.get("base_commit"))
        guard_ok = gres.ok
        guard_errors = gres.errors

    phase_res = evaluate_phase_gate(repo_root, "resume", change_id)
    latest_ptr = repo_root / normalize_rel_path(profile.paths.artifacts_dir) / "validations" / "latest.json"
    freshness_issues: list[str] = []
    if latest_ptr.is_file():
        try:
            rep_path = latest_report_path(repo_root, latest_ptr.parent.parent)
            freshness_issues = verify_report_freshness(
                repo_root, rep_path, change_id=change_id, max_age_hours=profile.gates.evidence_max_age_hours
            )
        except (OSError, ValueError) as exc:
            freshness_issues = [str(exc)]
    else:
        freshness_issues = ["品質ゲート検証がまだ実行されていません。"]

    next_action = "続行可能"
    if not guard_ok:
        next_action = "未承認または範囲外の保護対象変更を解消してください（承認記録の確認または差し戻し）。"
    elif not phase_res.ok:
        next_action = "再開ゲートエラーを解消してください。"
    elif freshness_issues:
        next_action = f"作業再開後に `guarded-harness validate --strict --change-id {change_id}` で最新の品質ゲートを実行してください。"

    return {
        "change_id": change_id,
        "workflow": baseline.get("workflow"),
        "issue": baseline.get("issue"),
        "base_commit": baseline.get("base_commit"),
        "current_head": current_head,
        "base_matches_head": base_matches_head,
        "current_phase": state.current_phase if state else "unknown",
        "completed_phases": state.completed_phases if state else [],
        "repair_attempts": state.repair_attempts if state else 0,
        "changed_files_count": len(changed_paths),
        "changed_files": changed_paths,
        "approval_guard_ok": guard_ok,
        "approval_guard_errors": guard_errors,
        "resume_gate_ok": phase_res.ok,
        "resume_gate_errors": phase_res.errors,
        "resume_gate_warnings": phase_res.warnings,
        "validation_freshness_issues": freshness_issues,
        "recommended_next_action": next_action,
    }


def finish_workflow(repo_root: Path, change_id: str) -> dict[str, Any]:
    """品質ゲート鮮度・承認ガード・ship ゲート・任意署名を統合検証し完了可否を判定する。"""
    validate_change_id(change_id)
    profile = load_project_profile(repo_root)
    wf_dir = workflow_dir(repo_root, change_id)
    baseline_path = wf_dir / "baseline.json"
    if not baseline_path.is_file():
        raise FileNotFoundError(f"変更ID '{change_id}' の開始記録がありません。")
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))

    # 1. 最新品質ゲートレポートの鮮度・ワークツリー一致検証
    latest_ptr = repo_root / normalize_rel_path(profile.paths.artifacts_dir) / "validations" / "latest.json"
    if not latest_ptr.is_file():
        raise ValueError("品質ゲート検証結果がありません。先に `validate --strict` を実行してください。")
    report_path = latest_report_path(repo_root, latest_ptr.parent.parent)
    freshness = verify_report_freshness(
        repo_root, report_path, change_id=change_id, max_age_hours=profile.gates.evidence_max_age_hours
    )
    if freshness:
        raise ValueError("; ".join(freshness))

    # 2. ship フェーズゲート（承認ガード + 修復上限 + 独立レビュー検証）
    ship_res = evaluate_phase_gate(repo_root, "ship", change_id)
    if not ship_res.ok:
        raise ValueError("; ".join(ship_res.errors))

    # 3. 信頼環境での任意 OpenSSH 署名検証（設定で有効時のみ）
    if profile.gates.require_signed_attestation:
        for role in ("review", "acceptance"):
            att_path = wf_dir / f"{role}.json"
            if not att_path.is_file():
                raise ValueError(f"署名済み証跡ファイルが不足しています: {att_path.name}")
            stmt = verify_ssh_attestation(att_path, role)
            if stmt.get("verdict") != "PASS":
                raise ValueError(f"署名済み証跡 '{role}' が PASS ではありません。")

    return {
        "state": "READY_FOR_REVIEW",
        "change_id": change_id,
        "workflow": baseline.get("workflow"),
        "baseline_digest": canonical_sha256(baseline),
        "validation_report": report_path.relative_to(repo_root).as_posix(),
        "completed_at": datetime.now(UTC).isoformat(),
    }


def run_workflow_validation(repo_root: Path, change_id: str) -> dict[str, Any]:
    """変更IDに紐付けて品質ゲート一括検証を実行する。"""
    validate_change_id(change_id)
    summary = run_quality_gates(repo_root, strict=True, change_id=change_id, run_tests=True)
    return {
        "change_id": change_id,
        "ok": summary.ok,
        "run_id": summary.run_id,
        "report_path": summary.report_path.relative_to(repo_root).as_posix(),
        "gates": [
            {"guard": g.guard, "target": g.target, "status": g.status, "violation": g.violation}
            for g in summary.gates
        ],
    }
