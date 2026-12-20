"""Evaluate the evidence required at each workflow boundary."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, StrictBool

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
    ProjectProfile,
    ValidationVerdict,
    WorkflowPhase,
)
from harness.core.paths import ensure_within_repo
from harness.validation.quality_gate import latest_report_path, verify_report_freshness


@dataclass
class PhaseGateResult:
    ok: bool
    phase: WorkflowPhase
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Requirements:
    approval: bool = False
    state: bool = False
    completed: bool = False
    review: bool = False


_WORK = _Requirements(approval=True, state=True)
_RELEASE = _Requirements(approval=True, state=True, completed=True, review=True)
_REQUIREMENTS: dict[WorkflowPhase, _Requirements] = {
    "plan": _Requirements(),
    "approval": _Requirements(approval=True),
    "recover": _WORK,
    "resume": _WORK,
    "build": _Requirements(approval=True, state=True, completed=True),
    "validate": _RELEASE,
    "ship": _RELEASE,
}


def _artifacts(root: Path, profile: ProjectProfile) -> Path:
    return ensure_within_repo(root, profile.paths.artifacts_dir)


def state_file_path(repo_root: Path, change_id: str) -> Path:
    validate_change_id(change_id)
    base = _artifacts(repo_root, load_project_profile(repo_root))
    return ensure_within_repo(repo_root, base / "gates" / f"{change_id}.state.json")


def verdict_file_path(repo_root: Path, change_id: str) -> Path:
    validate_change_id(change_id)
    base = _artifacts(repo_root, load_project_profile(repo_root))
    return ensure_within_repo(repo_root, base / "verdicts" / f"{change_id}.json")


def _read_state(file: Path, cid: str) -> PhaseGateState:
    data = PhaseGateState.model_validate_json(file.read_bytes())
    if data.change_id != cid or any(n < 0 for n in data.same_issue_attempts.values()):
        raise ValueError(f"変更 {cid} の状態記録が不正です。")
    return data


def _limits(state: PhaseGateState, profile: ProjectProfile) -> Iterator[str]:
    per_issue = min(state.max_same_issue_repairs, profile.gates.max_same_issue_repairs)
    overall = min(state.max_repair_cycles, profile.gates.max_repair_cycles)
    for key, used in state.same_issue_attempts.items():
        if used > per_issue:
            yield f"SAME_ISSUE_REPAIR_LIMIT_EXCEEDED: {key} ({used}/{per_issue})"
    if state.repair_attempts > overall:
        yield f"TOTAL_REPAIR_LIMIT_EXCEEDED: {state.repair_attempts}/{overall}"


def record_repair_attempt(
    repo_root: Path, change_id: str, issue_key: str, reason: str = ""
) -> PhaseGateState:
    file = state_file_path(repo_root, change_id)
    config = load_project_profile(repo_root)
    if file.exists():
        previous = _read_state(file, change_id)
    else:
        previous = PhaseGateState(
            change_id=change_id,
            max_same_issue_repairs=config.gates.max_same_issue_repairs,
            max_repair_cycles=config.gates.max_repair_cycles,
        )
    counts = Counter(previous.same_issue_attempts)
    counts.update([issue_key])
    attempt = previous.model_copy(
        update={
            "current_phase": "recover",
            "same_issue_attempts": dict(counts),
            "repair_attempts": previous.repair_attempts + 1,
            "updated_at": datetime.now(UTC).isoformat(),
            "last_failure_reason": reason or f"repair triggered for {issue_key}",
        }
    )
    # Persist even a refused attempt so a later resume cannot reset the budget.
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes((attempt.model_dump_json(indent=2) + "\n").encode())
    problems = list(_limits(attempt, config))
    if problems:
        raise ValueError("\n".join(problems))
    return attempt


class _Sync(BaseModel):
    ok: StrictBool
    review_candidates: list[object]


def _review_reports(root: Path, base: Path, review: ValidationVerdict) -> Iterator[str]:
    latest = ensure_within_repo(root, base / "validations/latest.json")
    sync = ensure_within_repo(root, base / "reports/spec-sync-latest.json")
    if latest.exists():
        file = latest_report_path(root, base)
        yield from verify_report_freshness(
            root, file, change_id=review.change_id, max_age_hours=load_project_profile(root).gates.evidence_max_age_hours
        )
        run_sync = ensure_within_repo(root, file.with_name("spec-sync.json"))
        if run_sync.exists():
            sync = run_sync
    else:
        yield "品質ゲート未実行です。変更 ID を指定して validate --strict を実行してください。"
    if not sync.exists():
        return
    report = _Sync.model_validate_json(sync.read_bytes())
    if not report.ok:
        yield "SpecSyncGuard の指摘が解決していません。"
    if report.review_candidates:
        if review.spec_sync_decision not in {"updated", "no_spec_change_justified"}:
            yield "仕様変更の要否を spec_sync_decision に記録してください。"
        elif (
            review.spec_sync_decision == "no_spec_change_justified"
            and not review.spec_sync_note.strip()
        ):
            yield "仕様を変更しない理由を spec_sync_note に記録してください。"


def _review(
    root: Path,
    config: ProjectProfile,
    state: PhaseGateState,
    tests_changed: bool,
) -> Iterator[str]:
    path = verdict_file_path(root, state.change_id)
    if not path.is_file():
        yield f"独立レビュー判定がありません ({path.name})"
        return
    review = ValidationVerdict.model_validate_json(path.read_bytes())
    if (review.change_id, review.workflow) != (state.change_id, state.workflow):
        yield "独立レビューの change_id または workflow が状態記録と一致しません。"
    if (
        config.gates.require_independent_reviewer
        and state.workflow in {"standard", "strict", "refactor"}
        and review.developer_id.strip().casefold() == review.reviewer_id.casefold()
    ):
        yield "自己承認禁止。実装担当者以外のレビューが必要です。"
    if not review.developer_id.strip():
        yield "実装担当者が未記入です。"
    if review.verdict != "PASS":
        yield f"独立レビュー未通過 ({review.verdict})"
    if review.blocking_issues:
        yield f"ブロッキング指摘が {len(review.blocking_issues)} 件あります。"
    if not any(item.strip() for item in review.evidence_paths):
        yield "レビューの evidence_paths を指定してください。"
    if tests_changed and not review.test_semantics_reviewed:
        yield "変更したテストの意味と期待値を確認し test_semantics_reviewed を記録してください。"
    yield from _review_reports(root, _artifacts(root, config), review)


def _evaluate(root: Path, cid: str, phase: WorkflowPhase, warnings: list[str]) -> Iterator[str]:
    config = load_project_profile(root)
    if phase == "recon":
        if not (root / "recovery/code-graph.json").is_file():
            warnings.append("code-graph を実行するとソースの一覧を確認できます。")
        return

    required = _REQUIREMENTS[phase]
    folder = ensure_within_repo(root, config.paths.changes_dir) / cid
    for doc in ("proposal.md", "design.md", "tasks.md"):
        if not ensure_within_repo(root, folder / doc).is_file():
            yield f"変更計画に {doc} がありません ({cid})"
    if not required.approval:
        return

    record = approval_file_path(root, cid, config)
    plan = ensure_within_repo(root, _artifacts(root, config) / "workflows" / cid / "baseline.json")
    planned: set[str] = set()
    if plan.is_file():
        data = json.loads(plan.read_bytes())
        if not isinstance(data, dict) or data.get("change_id") != cid:
            raise ValueError("変更計画の ID が一致しません。")
        paths = data["planned_protected_paths"]
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            raise ValueError("保護対象の予定パスが不正です。")
        planned.update(paths)
    if record.exists():
        approval = ApprovalRecord.model_validate_json(record.read_bytes())
        for issue in verify_approval_record_integrity(approval, config):
            yield f"[{issue.code}] {issue.path}: {issue.message}"
        planned.difference_update(approval.approved_paths, approval.rejected_paths)
    if planned:
        yield f"編集前にユーザーの承認が必要です。未確認の変更予定: {', '.join(sorted(planned))}"

    file = state_file_path(root, cid)
    state = _read_state(file, cid) if file.exists() else None
    tests_changed = False
    if is_git_repo(root):
        baseline = state.base_commit if state else None
        changes = check_protected_changes(
            root, change_id=cid, base_ref=baseline, require_applied=required.completed and record.exists()
        )
        if not changes.ok:
            yield from changes.errors or ["保護対象の承認を確認できません。"]
        tests_changed = any(
            classify_protected_path(name, config) == "test" for name in changes.protected_changes
        )
        if phase == "resume" and baseline:
            head = get_head_commit(root)
            if head and head != baseline:
                warnings.append(f"HEAD が開始時から変わりました ({baseline[:10]} → {head[:10]})。")

    if not required.state:
        return
    if state is None:
        yield f"状態記録がありません ({file.name})"
        return
    yield from _limits(state, config)
    if required.completed:
        if not state.tasks_completed:
            yield "未完了のタスクがあります (tasks_completed)。"
        if not state.build_green:
            yield "テストまたはビルドが未通過です (build_green)。"
    if required.review:
        yield from _review(root, config, state, tests_changed)


def evaluate_phase_gate(repo_root: Path, phase: WorkflowPhase, change_id: str) -> PhaseGateResult:
    validate_change_id(change_id)
    warnings: list[str] = []
    errors: list[str] = []
    try:
        errors.extend(_evaluate(repo_root.resolve(), change_id, phase, warnings))
    except (ValueError, OSError, KeyError) as error:
        errors.append(f"{phase} の検証に必要な記録が不正です ({error})")
    return PhaseGateResult(not errors, phase, errors, warnings)
