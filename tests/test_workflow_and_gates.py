"""開発工程・フェーズゲート・テスト鮮度・モデル設定テストスイート。

@file tests/test_workflow_and_gates.py
@description 5ルート自動分類、フェーズゲート正常進行・省略検出、0件/欠損テスト不合格、
    古い検証結果の再利用検出、修復回数上限（同一問題・全体）、中断・再開、
    モデル設定のローカル上書きとフォールバック、技術スタック自動検出を検証する。
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from harness.adapters.command import parse_json_test_report, parse_junit_xml, parse_nunit_xml
from harness.core.config import load_models_config, resolve_role_model
from harness.core.models import PhaseGateState, ValidationVerdict
from harness.core.profile_detector import detect_project_profile
from harness.validation.quality_gate import run_quality_gates, verify_report_freshness
from harness.workflow.engine import inspect_resume_state, start_workflow
from harness.workflow.phase_gate import (
    evaluate_phase_gate,
    record_repair_attempt,
    state_file_path,
    verdict_file_path,
)
from harness.workflow.router import classify_workflow


def _init_min_repo(tmp_path: Path, *, with_tests: bool = False) -> Path:
    repo = tmp_path / "wf_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev User"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.invalid"], cwd=str(repo), check=True, capture_output=True)
    (repo / "harness.yaml").write_text(
        """schema_version: 1
project:
  name: wf-demo
  type: cli
  languages: [python]
  has_ui: false
gates:
  max_repair_cycles: 3
  max_same_issue_repairs: 2
  require_independent_reviewer: true
""",
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    if with_tests:
        with (repo / "harness.yaml").open("a", encoding="utf-8") as config:
            config.write('commands:\n  test: ["{python}", "-m", "unittest", "checks.py"]\n')
        (repo / "checks.py").write_text(
            "import unittest\nclass Check(unittest.TestCase):\n    def test_sum(self): self.assertEqual(1+1, 2)\n",
            encoding="utf-8",
        )
    (repo / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    return repo


def test_five_route_classification(tmp_path: Path) -> None:
    """自然言語依頼から FAST / STANDARD / STRICT / RECOVERY / REFACTOR を自動分類すること。"""
    repo = _init_min_repo(tmp_path)
    assert classify_workflow(repo, "既存システムの仕様復元と旧新比較を行う") == "recovery"
    assert classify_workflow(repo, "振る舞いを維持したまま内部構造をリファクタリングする") == "refactor"
    assert classify_workflow(repo, "DBマイグレーションと認証・権限チェックを追加する") == "strict"
    assert classify_workflow(repo, "ボタンのタイポと文言修正") == "fast"
    assert classify_workflow(repo, "注文金額の割引計算機能を追加する") == "standard"


def test_phase_gate_normal_and_missing_steps_and_self_review(tmp_path: Path) -> None:
    """必須工程省略、SKIPPED判定、自己承認レビューを拒否し、独立PASS判定で通過すること。"""
    repo = _init_min_repo(tmp_path, with_tests=True)
    cid = "add-feature"

    # plan 成果物欠落は FAIL
    assert not evaluate_phase_gate(repo, "plan", cid).ok

    change_dir = repo / "openspec" / "changes" / cid
    change_dir.mkdir(parents=True)
    for fname in ("proposal.md", "design.md", "tasks.md"):
        (change_dir / fname).write_text("- [x] done\n", encoding="utf-8")
    assert evaluate_phase_gate(repo, "plan", cid).ok

    # build 状態未生成は FAIL
    assert not evaluate_phase_gate(repo, "build", cid).ok

    sfile = state_file_path(repo, cid)
    sfile.parent.mkdir(parents=True, exist_ok=True)
    state = PhaseGateState(change_id=cid, workflow="standard", tasks_completed=True, build_green=True)
    sfile.write_text(state.model_dump_json(indent=2), encoding="utf-8")
    assert evaluate_phase_gate(repo, "build", cid).ok

    # 自己承認レビューは拒否
    vfile = verdict_file_path(repo, cid)
    vfile.parent.mkdir(parents=True, exist_ok=True)
    self_verdict = ValidationVerdict(
        change_id=cid,
        workflow="standard",
        reviewer_id="dev-1",
        developer_id="dev-1",
        verdict="PASS",
        checked_at=datetime.now(UTC).isoformat(),
        evidence_paths=["artifacts/validations/latest.json"],
    )
    vfile.write_text(self_verdict.model_dump_json(indent=2), encoding="utf-8")
    res_self = evaluate_phase_gate(repo, "validate", cid)
    assert not res_self.ok
    assert any("自己承認禁止" in e for e in res_self.errors)

    # SKIPPED 判定も拒否
    skip_verdict = self_verdict.model_copy(update={"reviewer_id": "rev-1", "verdict": "SKIPPED"})
    vfile.write_text(skip_verdict.model_dump_json(indent=2), encoding="utf-8")
    assert not evaluate_phase_gate(repo, "validate", cid).ok

    # 独立レビュー PASS + 証跡ありで通過
    pass_verdict = self_verdict.model_copy(update={"reviewer_id": "rev-1", "verdict": "PASS"})
    vfile.write_text(pass_verdict.model_dump_json(indent=2), encoding="utf-8")
    assert not evaluate_phase_gate(repo, "ship", cid).ok
    summary = run_quality_gates(repo, change_id=cid)
    assert summary.ok, summary.blocking_gates
    assert evaluate_phase_gate(repo, "ship", cid).ok
    assert verify_report_freshness(repo, summary.report_path, change_id="different")
    (summary.report_path.parent / "test-run.log").write_text("changed", encoding="utf-8")
    assert not evaluate_phase_gate(repo, "ship", cid).ok


def test_repair_limits_same_issue_and_total(tmp_path: Path) -> None:
    """同一問題の修復上限および全体修復回数上限を超過したら停止すること。"""
    repo = _init_min_repo(tmp_path)
    record_repair_attempt(repo, "fix-loop", "issue-a", "retry 1")
    record_repair_attempt(repo, "fix-loop", "issue-a", "retry 2")
    with pytest.raises(ValueError, match="SAME_ISSUE_REPAIR_LIMIT_EXCEEDED"):
        record_repair_attempt(repo, "fix-loop", "issue-a", "retry 3")

    # 別問題でも全体上限 (3回) を超えれば停止
    record_repair_attempt(repo, "fix-total", "issue-1")
    record_repair_attempt(repo, "fix-total", "issue-2")
    record_repair_attempt(repo, "fix-total", "issue-3")
    with pytest.raises(ValueError, match="TOTAL_REPAIR_LIMIT_EXCEEDED"):
        record_repair_attempt(repo, "fix-total", "issue-4")


def test_zero_tests_missing_results_and_stale_validation_rejected(tmp_path: Path) -> None:
    """0件テスト・結果欠損・ワークツリー改変後の古い結果・期限切れ結果がすべて不合格になること。"""
    empty_xml = tmp_path / "empty.xml"
    empty_xml.write_text('<testsuite tests="0" failures="0"></testsuite>', encoding="utf-8")
    ok, *_ = parse_junit_xml(empty_xml)
    assert not ok

    ok_missing, *_ = parse_json_test_report(tmp_path / "missing.json")
    assert not ok_missing

    repo = _init_min_repo(tmp_path)
    # テスト未設定の strict 検証は NOT_RUN で失敗
    summary = run_quality_gates(repo, strict=True, run_tests=True)
    assert not summary.ok
    assert any(g.guard == "TestExecutionGuard" and g.status == "NOT_RUN" for g in summary.gates)

    # ワークツリー変更後の古いレポート再利用を検出
    rep_data = json.loads(summary.report_path.read_text(encoding="utf-8"))
    rep_data["ok"] = True
    summary.report_path.write_text(json.dumps(rep_data), encoding="utf-8")
    assert any("TestExecutionGuard" in e for e in verify_report_freshness(repo, summary.report_path))

    (repo / "src" / "main.py").write_text("print('modified')\n", encoding="utf-8")
    stale_errs = verify_report_freshness(repo, summary.report_path)
    assert any("STALE_VALIDATION_RESULT" in e for e in stale_errs)

    # 25時間前の古いレポートも検出
    rep_data["executed_at"] = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    summary.report_path.write_text(json.dumps(rep_data), encoding="utf-8")
    expired_errs = verify_report_freshness(repo, summary.report_path, max_age_hours=24)
    assert any("有効期限" in e for e in expired_errs)


def test_workflow_start_and_resume_revalidation(tmp_path: Path) -> None:
    """中断後の再開（resume）で基準コミット・実差分・承認整合性・鮮度が再検証されること。"""
    repo = _init_min_repo(tmp_path)
    change_dir = repo / "openspec" / "changes" / "resume-case"
    change_dir.mkdir(parents=True)
    for fname in ("proposal.md", "design.md", "tasks.md"):
        (change_dir / fname).write_text("- [ ] wip\n", encoding="utf-8")

    start_workflow(repo, "resume-case", issue="Issue #42", mode="standard", planned_paths=["src/main.py"])
    (repo / "src" / "main.py").write_text("print('updated')\n", encoding="utf-8")

    info = inspect_resume_state(repo, "resume-case")
    assert info["base_matches_head"] is True
    assert info["approval_guard_ok"] is True
    assert info["resume_gate_ok"] is True
    assert "src/main.py" in info["changed_files"]


def test_models_config_local_override_and_profile_detection(tmp_path: Path) -> None:
    """モデル設定のツール標準フォールバック・ローカル上書き、および多言語プロファイル検出を確認する。"""
    repo = tmp_path / "node_proj"
    repo.mkdir()
    (repo / "package.json").write_text(
        json.dumps({"name": "demo-web", "dependencies": {"express": "4.0.0", "sqlite3": "5.0.0"}, "scripts": {"test": "node test.js"}}),
        encoding="utf-8",
    )
    det = detect_project_profile(repo)
    assert "javascript" in det.profile.project.languages
    assert det.profile.project.has_api is True
    assert det.profile.project.has_database is True

    # 既定では未確認モデルIDを含まず tool_default で解決される
    mcfg = load_models_config(repo)
    assert resolve_role_model(mcfg, "developer", "codex")["resolved_model"] == "tool_default"

    # ローカル上書き (.harness/models.local.yaml) のみ反映される
    local_cfg = repo / ".harness" / "models.local.yaml"
    local_cfg.parent.mkdir(parents=True)
    local_cfg.write_text("roles:\n  reviewer:\n    model_override: local-verified-reviewer\n", encoding="utf-8")
    mcfg2 = load_models_config(repo)
    assert resolve_role_model(mcfg2, "reviewer")["resolved_model"] == "local-verified-reviewer"

@pytest.mark.parametrize("value", [-1, True, "bad", 1.5, None])
def test_invalid_result_counts_are_rejected(tmp_path: Path, value: object) -> None:
    report = tmp_path / "result.json"
    report.write_text(json.dumps({"total": value, "passed": value}), encoding="utf-8")
    assert not parse_json_test_report(report)[0]


def test_xml_rejects_contradictory_and_malformed_results(tmp_path: Path) -> None:
    report = tmp_path / "results.xml"
    report.write_text('<testsuite failures="1"><testcase/></testsuite>', encoding="utf-8")
    assert not parse_junit_xml(report)[0]
    for total in ("1", "invalid"):
        report.write_text(
            f'<test-run total="{total}" passed="1" failed="0"><test-case result="Failed"/></test-run>',
            encoding="utf-8",
        )
        assert not parse_nunit_xml(report)[0]


def test_exit_zero_and_configured_commands(tmp_path: Path) -> None:
    (tmp_path / "harness.yaml").write_text(
        'schema_version: 1\nproject: {name: demo, type: cli, languages: [python]}\n'
        'commands:\n  test: ["{python}", "empty.py"]\n  code_quality: ["{python}", "fail.py"]\n'
        '  schema_inspect: ["{python}", "empty.py"]\n  db_verify: ["{python}", "fail.py"]\n',
        encoding="utf-8",
    )
    (tmp_path / "empty.py").write_text("print('0 passed')", encoding="utf-8")
    (tmp_path / "fail.py").write_text("raise SystemExit(1)", encoding="utf-8")
    result = run_quality_gates(tmp_path)
    assert not result.ok
    statuses = {g.target: g.status for g in result.gates}
    assert statuses["configured-test-runner"] == "FAIL"
    assert statuses["code_quality"] == statuses["db_verify"] == "FAIL"
    assert statuses["schema_inspect"] == "PASS"


def test_interrupted_run_invalidates_previous_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from harness.reporting.quality_report import generate_quality_report
    from harness.validation.quality_gate import latest_report_path

    repo = _init_min_repo(tmp_path, with_tests=True)
    passed = run_quality_gates(repo, change_id="interrupted")
    assert passed.ok
    assert latest_report_path(repo, repo / "artifacts") == passed.report_path

    def interrupt(root: Path) -> str:
        raise InterruptedError("stopped")

    with monkeypatch.context() as patch:
        patch.setattr("harness.validation.quality_gate.compute_workspace_fingerprint", interrupt)
        with pytest.raises(InterruptedError):
            run_quality_gates(repo, change_id="interrupted")
    interrupted = latest_report_path(repo, repo / "artifacts")
    assert interrupted != passed.report_path
    assert verify_report_freshness(repo, interrupted)
    assert generate_quality_report(repo)[2]["latest_validation"]["ok"] is False
