"""SpecShip 統合フェーズ境界ゲート（8工程対応・承認優先・修復上限強制）。

@file src/harness/workflow/phase_gate.py
@description RECON / PLAN / APPROVAL / BUILD / VALIDATE / RECOVER / SHIP / RESUME の
    各フェーズ遷移条件を機械検証する。

Why:
    要件13「SpecShipを開発工程の進行役として利用し、既存の承認・安全性・品質ガードを
    置き換えないこと」「自律モードによって仕様・テストの変更承認を省略できないようにすること」
    「同一問題の修復回数および全体の再試行回数に上限を設けること」をコード上で強制するため。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from harness.approval.guard import (
    check_protected_changes,
    classify_protected_path,
    verify_approval_record_integrity,
)
from harness.approval.manager import approval_file_path, validate_change_id
from harness.core.config import load_project_profile
from harness.core.git_ops import get_head_commit, is_git_repo
from harness.core.models import (
    ApprovalRecord,
    PhaseGateState,
    SpecShipPhase,
    ValidationVerdict,
)
from harness.core.paths import ensure_within_repo, normalize_rel_path
from harness.validation.quality_gate import compute_workspace_fingerprint


@dataclass
class PhaseGateResult:
    """フェーズ境界ゲートの評価結果。"""

    ok: bool
    phase: SpecShipPhase
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def state_file_path(repo_root: Path, change_id: str) -> Path:
    validate_change_id(change_id)
    profile = load_project_profile(repo_root)
    rel = f"{normalize_rel_path(profile.paths.artifacts_dir)}/gates/{change_id}.state.json"
    return ensure_within_repo(repo_root, rel, forbid_symlinks=True)


def verdict_file_path(repo_root: Path, change_id: str) -> Path:
    validate_change_id(change_id)
    profile = load_project_profile(repo_root)
    rel = f"{normalize_rel_path(profile.paths.artifacts_dir)}/verdicts/{change_id}.json"
    return ensure_within_repo(repo_root, rel, forbid_symlinks=True)


def record_repair_attempt(repo_root: Path, change_id: str, issue_key: str, reason: str = "") -> PhaseGateState:
    """修復試行回数を記録し、同一問題上限または全体上限を超えた場合は例外で停止する。"""
    profile = load_project_profile(repo_root)
    sfile = state_file_path(repo_root, change_id)
    if sfile.is_file():
        state = PhaseGateState.model_validate(json.loads(sfile.read_text(encoding="utf-8")))
    else:
        state = PhaseGateState(
            change_id=change_id,
            max_repair_cycles=profile.gates.max_repair_cycles,
            max_same_issue_repairs=profile.gates.max_same_issue_repairs,
        )

    state.repair_attempts += 1
    state.same_issue_attempts[issue_key] = state.same_issue_attempts.get(issue_key, 0) + 1
    state.current_phase = "recover"
    state.last_failure_reason = reason or f"repair triggered for {issue_key}"

    sfile.parent.mkdir(parents=True, exist_ok=True)
    sfile.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")

    if state.same_issue_attempts[issue_key] > state.max_same_issue_repairs:
        raise ValueError(
            f"SAME_ISSUE_REPAIR_LIMIT_EXCEEDED: 同一問題 '{issue_key}' の修復試行回数 "
            f"({state.same_issue_attempts[issue_key]}) が上限 ({state.max_same_issue_repairs}) を超過しました。"
        )
    if state.repair_attempts > state.max_repair_cycles:
        raise ValueError(
            f"TOTAL_REPAIR_LIMIT_EXCEEDED: 全体の修復試行回数 ({state.repair_attempts}) が上限 "
            f"({state.max_repair_cycles}) を超過しました。人間へエスカレーションしてください。"
        )
    return state


def evaluate_phase_gate(
    repo_root: Path,
    phase: SpecShipPhase,
    change_id: str,
) -> PhaseGateResult:
    """SpecShip 統合工程のフェーズ境界ゲートをフェイルクローズで検証する。"""
    validate_change_id(change_id)
    profile = load_project_profile(repo_root)
    errors: list[str] = []
    warnings: list[str] = []

    changes_dir = repo_root / normalize_rel_path(profile.paths.changes_dir) / change_id
    sfile = state_file_path(repo_root, change_id)
    vfile = verdict_file_path(repo_root, change_id)
    app_file = approval_file_path(repo_root, change_id, profile)

    # RECON: 既存調査・コードグラフ確認
    if phase == "recon":
        graph = repo_root / "recovery" / "code-graph.json"
        if not graph.is_file():
            warnings.append("recovery/code-graph.json が未生成です（`code-graph` 実行を推奨）。")
        return PhaseGateResult(ok=True, phase=phase, errors=errors, warnings=warnings)

    # PLAN: 変更計画の必須3成果物検査
    if phase in ("plan", "approval", "build", "validate", "recover", "ship", "resume"):
        for fname in ("proposal.md", "design.md", "tasks.md"):
            if not (changes_dir / fname).is_file():
                errors.append(
                    f"変更計画成果物が不足しています: {normalize_rel_path(profile.paths.changes_dir)}/{change_id}/{fname}"
                )
    if phase == "plan":
        return PhaseGateResult(ok=len(errors) == 0, phase=phase, errors=errors, warnings=warnings)

    # APPROVAL 以降: 承認ガードは自律モードを含め一切省略不可
    if app_file.is_file():
        try:
            app_rec = ApprovalRecord.model_validate(json.loads(app_file.read_text(encoding="utf-8")))
            for iss in verify_approval_record_integrity(app_rec, profile):
                errors.append(f"[{iss.code}] {iss.path}: {iss.message}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"承認記録の形式が不正です: {exc}")

    if is_git_repo(repo_root):
        base_for_guard: str | None = None
        if sfile.is_file():
            try:
                base_for_guard = PhaseGateState.model_validate(
                    json.loads(sfile.read_text(encoding="utf-8"))
                ).base_commit
            except Exception:  # noqa: BLE001
                base_for_guard = None
        guard_res = check_protected_changes(repo_root, change_id=change_id, base_ref=base_for_guard)
        if not guard_res.ok:
            errors.extend(guard_res.errors)

    if phase == "approval":
        return PhaseGateResult(ok=len(errors) == 0, phase=phase, errors=errors, warnings=warnings)

    # RESUME: 中断再開時の基準コミット・承認・完了工程の再検証（要件13）
    if phase == "resume":
        if not sfile.is_file():
            errors.append(f"再開対象の状態ファイルが存在しません: {sfile.relative_to(repo_root).as_posix()}")
            return PhaseGateResult(ok=False, phase=phase, errors=errors, warnings=warnings)
        state = PhaseGateState.model_validate(json.loads(sfile.read_text(encoding="utf-8")))
        current_head = get_head_commit(repo_root) if is_git_repo(repo_root) else None
        if state.base_commit and current_head and state.base_commit != current_head:
            warnings.append(
                f"再開時の HEAD ({current_head[:10]}) が開始基準コミット ({state.base_commit[:10]}) から進んでいます。差分と承認を再確認してください。"
            )
        if state.repair_attempts > state.max_repair_cycles:
            errors.append(f"修復上限 ({state.max_repair_cycles}) を超過した状態のため自動再開できません。")
        return PhaseGateResult(ok=len(errors) == 0, phase=phase, errors=errors, warnings=warnings)

    # BUILD / RECOVER / VALIDATE / SHIP: 状態ファイル・修復上限・ビルド緑検査
    if not sfile.is_file():
        errors.append(f"フェーズ状態ファイルが存在しません: {sfile.relative_to(repo_root).as_posix()}")
        return PhaseGateResult(ok=False, phase=phase, errors=errors, warnings=warnings)

    try:
        state = PhaseGateState.model_validate(json.loads(sfile.read_text(encoding="utf-8")))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"状態ファイルの形式が不正です: {exc}")
        return PhaseGateResult(ok=False, phase=phase, errors=errors, warnings=warnings)

    if state.repair_attempts > profile.gates.max_repair_cycles:
        errors.append(
            f"修復試行回数 ({state.repair_attempts}) が全体上限 ({profile.gates.max_repair_cycles}) を超えています。"
        )
    for issue_key, count in state.same_issue_attempts.items():
        if count > profile.gates.max_same_issue_repairs:
            errors.append(
                f"同一問題 '{issue_key}' の修復試行回数 ({count}) が上限 ({profile.gates.max_same_issue_repairs}) を超えています。"
            )

    if phase == "recover":
        return PhaseGateResult(ok=len(errors) == 0, phase=phase, errors=errors, warnings=warnings)

    if not state.tasks_completed:
        errors.append("tasks_completed が false です（未完了タスクが残っています）。")
    if not state.build_green:
        errors.append("build_green が false です（テストまたはビルドが未通過です）。")

    if phase == "build":
        return PhaseGateResult(ok=len(errors) == 0, phase=phase, errors=errors, warnings=warnings)

    # VALIDATE / SHIP: 独立レビュー（ValidationVerdict）必須検査
    if not vfile.is_file():
        errors.append(f"独立レビュー判定ファイルがありません: {vfile.relative_to(repo_root).as_posix()}")
        return PhaseGateResult(ok=False, phase=phase, errors=errors, warnings=warnings)

    try:
        verdict = ValidationVerdict.model_validate(json.loads(vfile.read_text(encoding="utf-8")))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ValidationVerdict スキーマ違反: {exc}")
        return PhaseGateResult(ok=False, phase=phase, errors=errors, warnings=warnings)

    if verdict.change_id != change_id:
        errors.append(f"Verdict の change_id ({verdict.change_id}) が対象 ({change_id}) と一致しません。")

    if (
        profile.gates.require_independent_reviewer
        and verdict.workflow in ("standard", "strict", "refactor")
        and verdict.reviewer_id.strip().lower() == verdict.developer_id.strip().lower()
    ):
        errors.append(
            f"自己承認禁止違反: reviewer_id ('{verdict.reviewer_id}') と developer_id ('{verdict.developer_id}') が同一です。"
        )

    if verdict.verdict == "SKIPPED":
        errors.append("独立レビューが SKIPPED 状態のため通過できません（SpecShip 準拠）。")
    elif verdict.verdict != "PASS":
        errors.append(f"独立レビュー判定が PASS ではありません: {verdict.verdict}")

    if verdict.blocking_issues:
        errors.append(f"未解決のブロッキング指摘が {len(verdict.blocking_issues)} 件残っています。")
    if not verdict.evidence_paths:
        errors.append("独立レビュー判定に証跡パス（evidence_paths）が添付されていません。")

    # テスト変更時の意味上レビュー確認、および仕様同期要レビュー候補の明示判定を必須化
    if is_git_repo(repo_root):
        guard_for_tests = check_protected_changes(repo_root, change_id=change_id, base_ref=state.base_commit)
        changed_tests = [
            p for p in guard_for_tests.protected_changes if classify_protected_path(p, profile) == "test"
        ]
        if changed_tests and verdict.test_semantics_reviewed is not True:
            errors.append(
                "テスト変更が含まれていますが、独立レビューのテスト条件・期待結果の意味確認"
                "（ValidationVerdict.test_semantics_reviewed=true）が完了していません。"
            )

    artifacts_root = repo_root / normalize_rel_path(profile.paths.artifacts_dir)
    latest_ptr = artifacts_root / "validations" / "latest.json"
    sync_ptr = artifacts_root / "reports" / "spec-sync-latest.json"
    if latest_ptr.is_file():
        try:
            latest_meta = json.loads(latest_ptr.read_text(encoding="utf-8"))
            val_report = json.loads((repo_root / latest_meta["report_path"]).read_text(encoding="utf-8"))
            if val_report.get("workspace_fingerprint") != compute_workspace_fingerprint(repo_root):
                errors.append("STALE_VALIDATION_RESULT: 品質ゲート実行後にファイルが変更されているため再検証が必要です。")
            run_sync = (repo_root / latest_meta["report_path"]).parent / "spec-sync.json"
            if run_sync.is_file():
                sync_ptr = run_sync
        except Exception:  # noqa: BLE001
            pass

    if sync_ptr.is_file():
        try:
            sync_data = json.loads(sync_ptr.read_text(encoding="utf-8"))
            if not sync_data.get("ok", True):
                errors.append("SpecSyncGuard が失敗状態です（未定義CHK/API、DB保存漏れ、または画面仕様矛盾を解消してください）。")
            if sync_data.get("review_candidates"):
                if verdict.spec_sync_decision is None:
                    errors.append(
                        "実装・UI変更に対する仕様同期要レビュー候補が存在するため、"
                        "ValidationVerdict.spec_sync_decision（updated / no_spec_change_justified）が必須です。"
                    )
                elif verdict.spec_sync_decision == "no_spec_change_justified" and not verdict.spec_sync_note.strip():
                    errors.append(
                        "spec_sync_decision='no_spec_change_justified' の場合は spec_sync_note に根拠の記載が必要です。"
                    )
        except Exception:  # noqa: BLE001
            pass

    return PhaseGateResult(ok=len(errors) == 0, phase=phase, errors=errors, warnings=warnings)
