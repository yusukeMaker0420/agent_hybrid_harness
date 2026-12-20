"""統合品質ゲートオーケストレーター。

@file src/harness/validation/quality_gate.py
@description 設定スキーマ、AIツール同期、SHA-256 整合性、仕様整合性、
    トレーサビリティ・テスト品質監査、データ契約、汎用テスト実行、ビルド、静的解析、
    スクリーンショット適用判定、承認ガードを一括実行し、ワークツリー指紋と鮮度付きで
    検証レポートを保存する。必須ゲートが FAIL または BLOCKED の場合は非ゼロ終了を返す。

Why:
    要件29「テストを実行していない、対象テストが0件、結果ファイルが存在しない、
    以前の結果を使い回しているなどの状態を成功とみなさない」「適用対象外と未検証を区別する」を
    技術非依存の Core で確実に担保するため。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from harness.adapters.agent_tools import sync_all_tools
from harness.adapters.command import (
    GenericCommandBuildRunner,
    GenericCommandCodeQualityAnalyzer,
    GenericCommandStaticAnalyzer,
    GenericCommandTestRunner,
    run_safe_command,
)
from harness.approval.guard import check_protected_changes
from harness.approval.manager import approval_file_path
from harness.core.config import (
    load_agent_roles,
    load_external_sources,
    load_models_config,
    load_project_profile,
    load_workflows,
)
from harness.core.git_ops import collect_changed_entries, get_head_commit, is_git_repo
from harness.core.models import GateResult, GateStatus
from harness.core.paths import ensure_within_repo, normalize_rel_path, sha256_file
from harness.guards.integrity import verify_integrity_manifest
from harness.validation.contract_validator import run_contract_checks
from harness.validation.spec_sync import check_spec_sync
from harness.validation.spec_validator import check_specs
from harness.validation.traceability import compute_traceability
from harness.validation.visual_validator import run_visual_verification


@dataclass
class QualityGateRunSummary:
    """品質ゲート一括実行の総合結果。"""

    ok: bool
    run_id: str
    workspace_fingerprint: str
    base_commit: str | None
    executed_at: str
    report_path: Path
    gates: list[GateResult] = field(default_factory=list)

    @property
    def blocking_gates(self) -> list[GateResult]:
        return [g for g in self.gates if g.status in ("FAIL", "BLOCKED", "NOT_RUN")]


# === ワークツリー指紋計算（鮮度・改変チェック用） ===


def compute_workspace_fingerprint(repo_root: Path) -> str:
    """リポジトリ内の非生成ファイルのパスと SHA-256 から現在のワークツリー指紋を計算する。"""
    profile = load_project_profile(repo_root)
    ignored_dirs = {
        ".git",
        ".venv",
        "node_modules",
        ".pytest_cache",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
    artifacts_prefix = normalize_rel_path(profile.paths.artifacts_dir).rstrip("/") + "/"

    entries: list[str] = []
    for path in sorted(repo_root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel_path = path.relative_to(repo_root)
        if any(part in ignored_dirs for part in rel_path.parts):
            continue
        if path.suffix in {".pyc", ".pyo"}:
            continue
        rel = rel_path.as_posix()
        if rel.startswith(artifacts_prefix) or rel.startswith("site/"):
            continue
        entries.append(f"{rel}:{sha256_file(path)}")

    head = get_head_commit(repo_root) if is_git_repo(repo_root) else "no-git"
    payload = json.dumps({"head": head, "files": entries}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def latest_report_path(repo_root: Path, artifacts_root: Path) -> Path:
    """最新実行の記録だけを、指定された検証ディレクトリから参照する。"""
    folder = ensure_within_repo(repo_root, artifacts_root / "validations")
    pointer = ensure_within_repo(repo_root, folder / "latest.json")
    data = json.loads(pointer.read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("report_path"), str):
        raise ValueError("品質ゲートの参照情報が不正です。")
    report = ensure_within_repo(repo_root, data["report_path"])
    if report.parent.parent != folder or report.name != "validation.json" or report.parent.name != data.get("run_id"):
        raise ValueError("品質ゲートの参照先が不正です。")
    return report


def verify_report_freshness(
    repo_root: Path,
    report_path: Path,
    *,
    max_age_hours: int = 24,
    change_id: str | None = None,
) -> list[str]:
    """保存済み品質ゲートレポートが現行ワークツリーと一致し、有効期限内であるか検証する。"""
    if not report_path.is_file():
        return [f"品質ゲートレポートが存在しません: {report_path}"]
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"品質ゲートレポートを読み込めません: {exc}"]

    if not isinstance(data, dict) or not isinstance(data.get("gates"), list):
        return ["品質ゲートレポートの形式が不正です。"]
    errors: list[str] = []
    if change_id is not None and data.get("change_id") != change_id:
        errors.append("品質ゲートの change_id が一致しません。")
    if data.get("strict") is not True:
        errors.append("完了判定には --strict での再検証が必要です。")
    if data.get("run_id") != report_path.parent.name:
        errors.append("品質ゲートの run_id が一致しません。")
    profile = load_project_profile(repo_root)
    required = {"ConfigGuard", "TestExecutionGuard", "TraceabilityGuard", "InputStabilityGuard"}
    if is_git_repo(repo_root):
        required.add("ApprovalGuard")
    if profile.project.has_ui:
        required.add("ScreenshotGuard")
    if profile.commands.build:
        required.add("BuildGuard")
    if profile.commands.static_analysis:
        required.add("StaticAnalysisGuard")
    if profile.commands.code_quality:
        required.add("CodeQualityGuard")
    try:
        gates = [GateResult.model_validate(item) for item in data["gates"]]
        expected = {"SpecGuard", "SpecSyncGuard", "ScreenshotGuard", "BuildGuard", "StaticAnalysisGuard", "ApprovalGuard"}
        missing = expected - {gate.guard for gate in gates}
        if missing:
            errors.append(f"検証項目の欠落: {', '.join(sorted(missing))}")
        for name in ("schema_inspect", "db_verify"):
            if getattr(profile.commands, name) and not any(
                g.guard == "DataContractGuard" and g.target == name and g.status == "PASS" for g in gates
            ):
                errors.append(f"未通過: {name}")
        for gate in gates:
            if gate.status not in ("PASS", "NOT_APPLICABLE"):
                errors.append(f"{gate.guard}: {gate.status}")
            if gate.status == "PASS":
                required.discard(gate.guard)
            if gate.guard == "TestExecutionGuard" and not gate.evidence:
                errors.append("テスト実行の証跡がありません。")
            for rel, digest in gate.evidence.items():
                path = ensure_within_repo(repo_root, rel)
                if not path.is_file() or sha256_file(path) != digest:
                    errors.append(f"検証証跡の欠落または変更: {rel}")
    except (ValueError, OSError) as exc:
        errors.append(f"検証証跡が不正です: {exc}")
    if required:
        errors.append(f"必須ゲート未通過: {', '.join(sorted(required))}")
    current_fp = compute_workspace_fingerprint(repo_root)
    if data.get("workspace_fingerprint") != current_fp:
        errors.append("STALE_VALIDATION_RESULT: 検証後にファイルが変更されているため再検証が必要です。")

    executed_raw = data.get("executed_at")
    if not executed_raw:
        errors.append("検証日時の記録がありません。")
    else:
        try:
            executed_dt = datetime.fromisoformat(str(executed_raw))
        except ValueError:
            return [*errors, "検証日時が不正です。"]
        now_dt = datetime.now(UTC)
        if executed_dt.tzinfo is None:
            errors.append("検証日時にタイムゾーン情報がありません。")
        elif not (now_dt - timedelta(hours=max_age_hours) <= executed_dt <= now_dt + timedelta(minutes=2)):
            errors.append(f"STALE_VALIDATION_RESULT: 検証結果の有効期限（{max_age_hours}時間）を超過しています。")

    if data.get("ok") is not True:
        errors.append("直近の品質ゲート実行結果が合格ではありません。")
    return errors


# === 一括品質ゲート実行 ===


def run_quality_gates(
    repo_root: Path,
    *,
    strict: bool = True,
    change_id: str | None = None,
    run_tests: bool = True,
    base_ref: str | None = None,
    head_ref: str | None = None,
    ci_mode: bool = False,
    require_authentic_approval: bool = False,
    pr_approved_by: str | None = None,
) -> QualityGateRunSummary:
    """プロファイルに従い全品質ゲートを実行し、証跡付きレポートを保存する。"""
    repo_root = repo_root.resolve()
    profile = load_project_profile(repo_root)
    run_id = uuid.uuid4().hex[:12]
    artifacts_root = ensure_within_repo(repo_root, profile.paths.artifacts_dir)
    run_dir = ensure_within_repo(repo_root, artifacts_root / "validations" / run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    # 中断時も前回の合格結果に戻らないよう、開始時点で今回の検証へ切り替える。
    report_path = run_dir / "validation.json"
    latest_ptr = ensure_within_repo(repo_root, run_dir.parent / "latest.json")
    pointer = run_dir / "pointer.tmp"
    pointer.write_text(
        json.dumps({"run_id": run_id, "report_path": report_path.relative_to(repo_root).as_posix()}, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    pointer.replace(latest_ptr)

    base_commit = get_head_commit(repo_root) if is_git_repo(repo_root) else None
    fingerprint_before = compute_workspace_fingerprint(repo_root)
    gates: list[GateResult] = []

    def add_gate(
        guard: str,
        target: str,
        status: GateStatus,
        detail: str = "",
        evidence_paths: list[Path] | None = None,
    ) -> None:
        ev: dict[str, str] = {}
        for p in evidence_paths or []:
            if p.is_file() and p.resolve().is_relative_to(repo_root.resolve()):
                ev[p.relative_to(repo_root).as_posix()] = sha256_file(p)
        gates.append(
            GateResult(
                guard=guard,
                target=target,
                baseline_commit=base_commit,
                status=status,
                violation=detail if status in ("FAIL", "BLOCKED", "NOT_RUN") else "",
                evidence=ev,
                action="証跡を確認し修正後に再検証してください。" if status in ("FAIL", "BLOCKED", "NOT_RUN") else "",
                detail=detail,
            )
        )

    # 1. 設定スキーマ検証
    try:
        load_models_config(repo_root)
        load_external_sources(repo_root)
        load_agent_roles(repo_root)
        load_workflows(repo_root)
        add_gate("ConfigGuard", "project-profile-and-configs", "PASS", "全設定スキーマ検証通過")
    except Exception as exc:  # noqa: BLE001
        add_gate("ConfigGuard", "project-profile-and-configs", "FAIL", str(exc))

    # 2. スキル同期 & SHA-256 整合性検証
    if (repo_root / ".agents" / "skills").is_dir() or (repo_root / "skills").is_dir():
        sync_res = sync_all_tools(repo_root, check_only=True)
        if profile.gates.fail_on_sync_drift:
            add_gate(
                "SyncGuard",
                "agent-tools-sync",
                "PASS" if sync_res.ok else "FAIL",
                "; ".join(sync_res.errors) if sync_res.errors else f"{sync_res.skill_count} スキル同期済み",
            )
    else:
        add_gate("SyncGuard", "agent-tools-sync", "NOT_APPLICABLE", "スキルディレクトリ未配置")

    if profile.gates.fail_on_integrity_mismatch:
        integ = verify_integrity_manifest(repo_root)
        if (repo_root / ".harness" / "config" / "integrity-manifest.sha256").is_file():
            add_gate(
                "IntegrityGuard",
                "sha256-manifest",
                "PASS" if integ.ok else "FAIL",
                "; ".join(integ.errors) if integ.errors else f"{integ.verified_count} ファイル検証済み",
            )
        else:
            add_gate("IntegrityGuard", "sha256-manifest", "NOT_APPLICABLE", "マニフェスト未生成（`setup` または `sync` で生成）")

    # 3. 承認ガード検証（Git 管理下）
    if is_git_repo(repo_root):
        guard_res = check_protected_changes(
            repo_root,
            change_id=change_id,
            require_applied=bool(strict and change_id and approval_file_path(repo_root, change_id, profile).is_file()),
            base_ref=base_ref,
            head_ref=head_ref,
            ci_mode=ci_mode,
            require_authentic_approval=require_authentic_approval,
            pr_approved_by=pr_approved_by,
        )
        detail_msg = (
            "; ".join(guard_res.errors)
            if guard_res.errors
            else f"保護対象差分 {len(guard_res.protected_changes)} 件検証済み (authenticity={guard_res.authenticity_status})"
        )
        if guard_res.warnings and not guard_res.errors:
            detail_msg += f" | WARN: {'; '.join(guard_res.warnings)}"
        add_gate(
            "ApprovalGuard",
            change_id or "working-tree",
            "PASS" if guard_res.ok else "FAIL",
            detail_msg,
        )
        changed_map, _ = collect_changed_entries(repo_root, base_commit=base_ref, head_ref=head_ref)
        changed_paths = sorted(changed_map.keys())
    else:
        add_gate("ApprovalGuard", "working-tree", "NOT_APPLICABLE", "Git リポジトリ外のためスキップ")
        changed_paths = []

    # 4. 仕様整合性検証
    spec_rep, _ = check_specs(
        repo_root, forbid_sample_in_official=profile.gates.fail_on_sample_in_official_specs,
        run_openspec_cli=profile.gates.require_openspec_cli,
    )
    spec_json = run_dir / "spec-check.json"
    spec_json.write_text(spec_rep.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    if spec_rep.checked_files == 0 and spec_rep.passed and not profile.gates.require_openspec_cli:
        add_gate("SpecGuard", "official-specs", "NOT_APPLICABLE", "正式仕様ファイルが未登録です。", [spec_json])
    else:
        err_msgs = [f"[{i.code}] {i.file_path}: {i.message}" for i in spec_rep.issues if i.severity == "error"]
        if spec_rep.openspec_cli_status == "failed":
            err_msgs.append(f"OpenSpec: {spec_rep.openspec_cli_message}")
        add_gate(
            "SpecGuard",
            "official-specs",
            "PASS" if spec_rep.passed else "FAIL",
            "; ".join(err_msgs) if err_msgs else f"{spec_rep.valid_specs}/{spec_rep.checked_files} 仕様検証通過",
            [spec_json],
        )

    # 5. テスト実行（コマンド設定ありの場合）
    if run_tests:
        if profile.commands.test:
            test_res = GenericCommandTestRunner(profile).run_tests(repo_root, run_dir)
            test_ev = [repo_root / p for p in test_res.evidence_paths if (repo_root / p).is_file()]
            add_gate(
                "TestExecutionGuard",
                "configured-test-runner",
                test_res.status,
                test_res.error_message or f"total={test_res.total_count}, passed={test_res.passed_count}",
                test_ev,
            )
        else:
            status: GateStatus = "NOT_RUN" if (strict and profile.gates.fail_on_missing_test_results) else "NOT_APPLICABLE"
            add_gate(
                "TestExecutionGuard",
                "configured-test-runner",
                status,
                "commands.test が未設定のためテストを実行できません。",
            )
    else:
        add_gate("TestExecutionGuard", "configured-test-runner", "NOT_RUN", "--no-tests 指定によりテスト未実行")

    # 6. ビルド・静的解析（設定ありの場合のみ実行、未設定は NOT_APPLICABLE）
    build_res = GenericCommandBuildRunner(profile).run_build(repo_root, run_dir)
    add_gate(
        "BuildGuard",
        "configured-build-runner",
        build_res.status,
        build_res.error_message or build_res.not_run_reason or "ビルド通過",
        [repo_root / p for p in build_res.evidence_paths],
    )

    static_res = GenericCommandStaticAnalyzer(profile).run_static_analysis(repo_root, run_dir)
    add_gate(
        "StaticAnalysisGuard",
        "configured-static-analyzer",
        static_res.status,
        static_res.error_message or static_res.not_run_reason or "静的解析通過",
        [repo_root / p for p in static_res.evidence_paths],
    )

    if profile.commands.code_quality:
        quality = GenericCommandCodeQualityAnalyzer(profile).measure_quality(repo_root, run_dir)
        add_gate("CodeQualityGuard", "code_quality", quality.status, quality.error_message or "コード品質検査通過",
                 [repo_root / p for p in quality.evidence_paths])
    for name, command in (("schema_inspect", profile.commands.schema_inspect), ("db_verify", profile.commands.db_verify)):
        if command:
            result = run_safe_command(
                repo_root, command, adapter_type="DataContract", adapter_name=name,
                log_path=run_dir / f"{name}.log", timeout_seconds=profile.timeouts.command_seconds, profile=profile,
            )
            add_gate("DataContractGuard", name, result.status, result.error_message or "検証通過",
                     [repo_root / p for p in result.evidence_paths])

    # 7. トレーサビリティ & テスト品質監査
    trace_rep = compute_traceability(repo_root)
    trace_json = run_dir / "traceability.json"
    trace_json.write_text(json.dumps(trace_rep.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    trace_errors: list[str] = []
    for audit_issue in trace_rep.test_audit_issues:
        trace_errors.append(f"[{audit_issue.code}] {audit_issue.file_path} ({audit_issue.test_name}): {audit_issue.message}")
    if strict and profile.gates.fail_on_unverified_specs_in_strict and trace_rep.unverified_count > 0:
        trace_errors.append(f"未検証仕様が {trace_rep.unverified_count} 件（未検証チェック {trace_rep.unverified_checks_count} 件）あります。")
    add_gate(
        "TraceabilityGuard",
        "spec-to-test-traceability",
        "FAIL" if trace_errors else "PASS",
        "; ".join(trace_errors) if trace_errors else f"specs={len(trace_rep.spec_entries)}, discovered_tests={len(trace_rep.discovered_tests)}",
        [trace_json],
    )

    # 8. DB・API データ契約検証（契約なし時は NOT_APPLICABLE）
    for target_name, status_val, msg, ev_list in run_contract_checks(repo_root, changed_paths):
        add_gate("DataContractGuard", target_name, status_val, msg, ev_list)

    # 9. 仕様・画面・DB永続化と実装の同期漏れ検査
    spec_sync_rep = check_spec_sync(repo_root, base_ref=base_ref, head_ref=head_ref)
    spec_sync_json = run_dir / "spec-sync.json"
    spec_sync_json.write_text(
        json.dumps(spec_sync_rep.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    latest_sync_ptr = artifacts_root / "reports" / "spec-sync-latest.json"
    latest_sync_ptr.parent.mkdir(parents=True, exist_ok=True)
    latest_sync_ptr.write_text(
        json.dumps(spec_sync_rep.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    if not spec_sync_rep.applicable:
        add_gate("SpecSyncGuard", "impl-to-spec-sync", "NOT_APPLICABLE", "仕様・契約対象の変更なし", [spec_sync_json])
    elif not spec_sync_rep.ok:
        err_text = "; ".join(f"[{f.code}] {f.path}: {f.message}" for f in spec_sync_rep.hard_errors)
        add_gate("SpecSyncGuard", "impl-to-spec-sync", "FAIL", err_text, [spec_sync_json])
    else:
        add_gate(
            "SpecSyncGuard",
            "impl-to-spec-sync",
            "PASS",
            f"実装 {len(spec_sync_rep.checked_impl_files)} 件検査済み（要レビュー候補: {len(spec_sync_rep.review_candidates)} 件）",
            [spec_sync_json],
        )

    # 10. スクリーンショット撮影・比較・鮮度・承認整合性検証（UI なしプロジェクトは自動 NOT_APPLICABLE）
    vis_res = run_visual_verification(
        repo_root, run_capture=run_tests, change_id=change_id, strict=strict, base_ref=base_ref
    )
    add_gate("ScreenshotGuard", "ui-screenshots", vis_res.status, vis_res.message, vis_res.evidence_paths)

    # 10. 実行中のワークツリー安定性検証
    fingerprint_after = compute_workspace_fingerprint(repo_root)
    add_gate(
        "InputStabilityGuard",
        "workspace-fingerprint",
        "PASS" if fingerprint_before == fingerprint_after else "BLOCKED",
        "" if fingerprint_before == fingerprint_after else "品質ゲート実行中にワークツリーが変更されました。",
    )

    overall_ok = not any(g.status in ("FAIL", "BLOCKED", "NOT_RUN") for g in gates)
    executed_at = datetime.now(UTC).isoformat()
    payload: dict[str, Any] = {
        "ok": overall_ok,
        "strict": strict,
        "run_id": run_id,
        "change_id": change_id,
        "base_commit": base_commit,
        "workspace_fingerprint": fingerprint_after,
        "executed_at": executed_at,
        "gates": [g.model_dump() for g in gates],
    }
    temporary = run_dir / "validation.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    temporary.replace(report_path)

    return QualityGateRunSummary(
        ok=overall_ok,
        run_id=run_id,
        workspace_fingerprint=fingerprint_after,
        base_commit=base_commit,
        executed_at=executed_at,
        report_path=report_path,
        gates=gates,
    )
