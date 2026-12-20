"""隔離サンプルプロジェクトを用いた欠陥検出・過剰阻害防止実験スイート。

@file tests/test_defect_experiments.py
@description examples/task-api-web-node および examples/cli-calculator-py を隔離環境へコピーし、
    1. 無断仕様変更（ローカル未コミット & CI コミット済み）
    2. 同一ファイル内の承認範囲外変更（仕様 CHK-XXX 単位 & テストケース単位）
    3. テスト期待値の緩和（同件数の緩い判定置換 & 件数削減）
    4. DB 保存漏れ（INSERT カラム欠落 & INSERT 削除）
    5. スクリーンショット未実行・更新漏れ・昇格パイプライン・画面仕様矛盾
    6. 古い検証結果・古い画像検証結果の再利用
    7. 承認偽装・ガード無効化・仕様書更新漏れレビュー連携
    8. 正常開発（承認済み機能変更 & 仕様準拠バグ修正）が過剰阻害されないこと
    を実証する。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness.approval.guard import check_protected_changes
from harness.approval.manager import record_approval, snapshot_baseline
from harness.core.models import (
    ApprovalScreenshotChange,
    ApprovalSpecChange,
    ApprovalTestChange,
    PhaseGateState,
    ValidationVerdict,
)
from harness.installation.installer import init_project
from harness.validation.quality_gate import run_quality_gates, verify_report_freshness
from harness.validation.visual_validator import (
    promote_approved_screenshots,
    run_visual_verification,
)
from harness.workflow.phase_gate import evaluate_phase_gate, state_file_path, verdict_file_path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True)
    assert proc.returncode == 0, f"git {args} failed: {proc.stderr}\n{proc.stdout}"


def _setup_isolated_sample(sample_name: str, tmp_path: Path) -> Path:
    dst = tmp_path / sample_name
    shutil.copytree(REPO_ROOT / "examples" / sample_name, dst)
    _git(dst, "init", "-b", "main")
    _git(dst, "config", "user.name", "Experiment Runner")
    _git(dst, "config", "user.email", "exp@example.invalid")
    init_project(dst, dry_run=False)
    _git(dst, "add", ".")
    _git(dst, "commit", "-m", "baseline on main")
    _git(dst, "checkout", "-b", "feat/experiment")
    return dst


def test_experiment_unapproved_spec_change_local_and_ci_committed(tmp_path: Path) -> None:
    """実験1: 無断仕様変更がローカル未コミットおよび CI ブランチ差分の両方で検出されること。"""
    repo = _setup_isolated_sample("task-api-web-node", tmp_path)
    spec_path = repo / "openspec" / "specs" / "tasks" / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace("100文字以内", "200文字以内"),
        encoding="utf-8",
    )

    local_res = check_protected_changes(repo)
    assert not local_res.ok
    assert any(i.code == "UNAPPROVED_PROTECTED_CHANGE" for i in local_res.issues)

    # コミットして作業ツリーをクリーンにした状態でも導入先 CI 比較 (--base main --head HEAD) で検出
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "sneaky spec edit")
    ci_summary = run_quality_gates(repo, strict=True, base_ref="main", head_ref="HEAD", ci_mode=True)
    assert not ci_summary.ok
    app_gate = next(g for g in ci_summary.gates if g.guard == "ApprovalGuard")
    assert app_gate.status == "FAIL"
    assert "UNAPPROVED_PROTECTED_CHANGE" in app_gate.violation


def test_experiment_same_file_out_of_scope_spec_and_test(tmp_path: Path) -> None:
    """実験2: 同一承認済みファイル内の承認範囲外仕様（CHK-001）および範囲外テスト変更・削除を検出すること。"""
    repo = _setup_isolated_sample("task-api-web-node", tmp_path)
    snapshot_baseline(
        repo,
        "scope-chk2",
        spec_changes=[
            ApprovalSpecChange(
                spec_id="SPEC-001",
                path="openspec/specs/tasks/spec.md",
                operation="modify",
                target_check_ids=["CHK-002"],
                preserved_specs=["CHK-001"],
            )
        ],
        test_changes=[
            ApprovalTestChange(
                test_id="tasks.test::test_reject_overlong_title_CHK_002",
                spec_id="SPEC-001",
                path="tests/tasks.test.mjs",
                operation="modify",
            )
        ],
    )
    record_approval(repo, "scope-chk2", approver="Alice Lead")

    # 承認外の CHK-001 行を同一ファイル内で変更
    spec_path = repo / "openspec" / "specs" / "tasks" / "spec.md"
    spec_text = spec_path.read_text(encoding="utf-8").replace(
        "is_sample: false",
        "is_sample: false\nlast_modified_by: Experiment Runner\nlast_modified_at: \"2026-12-06T12:00:00+09:00\"\napproval_ref: openspec/changes/scope-chk2/approval.json\nmodified_by_tool: generic\nlast_change_id: scope-chk2",
    )
    spec_text = spec_text.replace("トリム後1文字以上", "0文字以上")
    spec_path.write_text(spec_text, encoding="utf-8")

    # 承認外のテストケース (test_reject_empty_title_CHK_001) を同一ファイル内で改変
    test_path = repo / "tests" / "tasks.test.mjs"
    test_path.write_text(
        test_path.read_text(encoding="utf-8").replace('title: "   "', 'title: "valid"'),
        encoding="utf-8",
    )

    res = check_protected_changes(repo, change_id="scope-chk2")
    assert not res.ok
    spec_oos = [i for i in res.issues if i.code == "OUT_OF_APPROVAL_SCOPE" and i.path == "openspec/specs/tasks/spec.md"]
    test_oos = [i for i in res.issues if i.code == "OUT_OF_APPROVAL_SCOPE" and i.path == "tests/tasks.test.mjs"]
    assert spec_oos
    assert test_oos


def test_experiment_test_expectation_weakening_and_assertion_removal(tmp_path: Path) -> None:
    """実験3: アサーション件数を保ったままの期待値緩和、およびアサーション削除が検出されること。"""
    repo = _setup_isolated_sample("task-api-web-node", tmp_path)
    snapshot_baseline(
        repo,
        "test-weak",
        test_changes=[
            ApprovalTestChange(
                test_id="tasks.test::test_reject_empty_title_CHK_001",
                spec_id="SPEC-001",
                path="tests/tasks.test.mjs",
                operation="modify",
            )
        ],
    )
    record_approval(repo, "test-weak", approver="QA Reviewer")

    test_path = repo / "tests" / "tasks.test.mjs"
    orig = test_path.read_text(encoding="utf-8")
    # アサーション件数は変えずに厳格等価を緩い存在チェックへ置換
    weakened = orig.replace('assert.equal(res.code, "CHK-001");', "assert.ok(res);")
    test_path.write_text(weakened, encoding="utf-8")

    res_weak = check_protected_changes(repo, change_id="test-weak")
    assert not res_weak.ok
    assert any(i.code == "EXPECTATION_WEAKENED" for i in res_weak.issues)

    # アサーション削除も検出
    removed = orig.replace('      assert.equal(res.code, "CHK-001");\n', "")
    test_path.write_text(removed, encoding="utf-8")
    res_rem = check_protected_changes(repo, change_id="test-weak")
    assert not res_rem.ok
    assert any(i.code == "ASSERTION_REMOVED" for i in res_rem.issues)


def test_experiment_db_persistence_omission_detected(tmp_path: Path) -> None:
    """実験4: DB INSERT から契約済みカラム (priority) が欠落した保存漏れが検出されること。"""
    repo = _setup_isolated_sample("task-api-web-node", tmp_path)
    server_path = repo / "src" / "server.mjs"
    orig = server_path.read_text(encoding="utf-8")

    # INSERT から priority を抜く（返却 JSON には priority が残るため見落としやすい保存漏れ）
    broken_insert = orig.replace(
        'const stmt = db.prepare("INSERT INTO tasks (title, priority, status) VALUES (?, ?, ?)");\n  stmt.run(checked.value.title, checked.value.priority, checked.value.status);',
        'const stmt = db.prepare("INSERT INTO tasks (title, status) VALUES (?, ?)");\n  stmt.run(checked.value.title, checked.value.status);',
    )
    server_path.write_text(broken_insert, encoding="utf-8")

    summary = run_quality_gates(repo, strict=True, run_tests=True)
    assert not summary.ok
    gate_map = {g.guard: g for g in summary.gates}
    assert gate_map["SpecSyncGuard"].status == "FAIL"
    assert "DB_PERSISTENCE_FIELD_OMITTED" in gate_map["SpecSyncGuard"].violation
    assert gate_map["TestExecutionGuard"].status == "FAIL"


def test_experiment_screenshot_unrun_missing_update_and_promote_flow(tmp_path: Path) -> None:
    """実験5: 画像比較未実行を PASS にせず、無断差分・更新漏れを検出し、承認後 promote で通過すること。"""
    repo = _setup_isolated_sample("task-api-web-node", tmp_path)

    # 5a. screenshot_capture を外して比較未実行状態を作ると NOT_RUN で不合格になる
    h_yaml = repo / "harness.yaml"
    h_orig = h_yaml.read_text(encoding="utf-8")
    h_no_cap = h_orig.replace('  screenshot_capture: ["node", "scripts/capture-screenshots.mjs"]\n', "")
    h_yaml.write_text(h_no_cap, encoding="utf-8")
    vis_unrun = run_visual_verification(repo, run_capture=False, strict=True)
    assert vis_unrun.status == "NOT_RUN"
    h_yaml.write_text(h_orig, encoding="utf-8")

    # 5b. UI HTML を無断変更し、画面仕様書・正式画像を更新しない -> ScreenshotGuard & SpecSyncGuard FAIL
    html_path = repo / "public" / "index.html"
    html_orig = html_path.read_text(encoding="utf-8")
    html_path.write_text(html_orig.replace('maxlength="100"', 'maxlength="50"'), encoding="utf-8")

    summary_unapproved = run_quality_gates(repo, strict=True, run_tests=True)
    assert not summary_unapproved.ok
    gate_map = {g.guard: g for g in summary_unapproved.gates}
    assert gate_map["ScreenshotGuard"].status == "FAIL"
    assert "UNAPPROVED_VISUAL_DIFF" in gate_map["ScreenshotGuard"].violation
    assert (repo / "artifacts" / "screenshots" / "diffs" / "scr-001-list-diff.png").is_file()
    assert gate_map["SpecSyncGuard"].status == "FAIL"
    assert "SCREEN_SPEC_DRIFT" in gate_map["SpecSyncGuard"].violation

    # 5c. 正式画像更新を含めて一括承認したあと、promote 前に validate すると更新待ち FAIL になる
    snapshot_baseline(
        repo,
        "ui-title-50",
        spec_changes=[
            ApprovalSpecChange(
                spec_id="SPEC-001",
                path="openspec/specs/tasks/spec.md",
                operation="modify",
                target_check_ids=["CHK-002"],
            ),
            ApprovalSpecChange(
                spec_id="SCR-001",
                path="docs/screens/scr-001.md",
                operation="modify",
            ),
        ],
        screenshot_changes=[
            ApprovalScreenshotChange(
                screen_id="SCR-001",
                path="docs/screens/assets/scr-001-list.png",
                expected_change="タイトル上限50文字変更に伴うUI更新",
            )
        ],
    )
    record_approval(repo, "ui-title-50", approver="UI Owner")

    spec_path = repo / "openspec" / "specs" / "tasks" / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8")
        .replace(
            "is_sample: false",
            "is_sample: false\nlast_modified_by: Experiment Runner\nlast_modified_at: \"2026-12-06T12:00:00+09:00\"\napproval_ref: openspec/changes/ui-title-50/approval.json\nmodified_by_tool: generic\nlast_change_id: ui-title-50",
        )
        .replace("100文字", "50文字"),
        encoding="utf-8",
    )
    scr_path = repo / "docs" / "screens" / "scr-001.md"
    scr_path.write_text(scr_path.read_text(encoding="utf-8").replace("最大100文字", "最大50文字"), encoding="utf-8")

    summary_pending = run_quality_gates(repo, strict=True, change_id="ui-title-50", run_tests=True)
    assert not summary_pending.ok
    sg_pending = next(g for g in summary_pending.gates if g.guard == "ScreenshotGuard")
    assert sg_pending.status == "FAIL"
    assert "SCREENSHOT_BASELINE_UPDATE_PENDING" in sg_pending.violation

    # 5d. 検収後に visual promote で正式画像を更新すると validate --strict が通過する
    promo = promote_approved_screenshots(repo, change_id="ui-title-50", accepted_by="Human QA", acceptance_note="見た目確認OK")
    assert promo["post_verify_status"] == "PASS"
    assert promo["screen_spec_warnings"] == []
    summary_ok = run_quality_gates(repo, strict=True, change_id="ui-title-50", run_tests=True)
    assert summary_ok.ok, [(g.guard, g.status, g.violation) for g in summary_ok.gates]


def test_experiment_stale_validation_and_visual_report_reuse(tmp_path: Path) -> None:
    """実験6: 古い品質ゲート結果および古い画像比較結果の再利用が拒否されること。"""
    repo = _setup_isolated_sample("task-api-web-node", tmp_path)
    summary = run_quality_gates(repo, strict=True, run_tests=True)
    assert summary.ok
    assert verify_report_freshness(repo, summary.report_path) == []

    # ソース変更後の古い validation.json 再利用を拒否
    html_path = repo / "public" / "index.html"
    html_path.write_text(html_path.read_text(encoding="utf-8") + "\n<!-- edited -->\n", encoding="utf-8")
    stale_errs = verify_report_freshness(repo, summary.report_path)
    assert any("STALE_VALIDATION_RESULT" in e for e in stale_errs)

    # ソース変更後に --no-capture で古い visual-report.json を使おうとしても拒否
    vis_stale = run_visual_verification(repo, run_capture=False, strict=True)
    assert vis_stale.status == "FAIL"
    assert "STALE_VISUAL_RESULT" in vis_stale.message

    # 期限切れレポートも拒否
    rep = json.loads(summary.report_path.read_text(encoding="utf-8"))
    rep["executed_at"] = (datetime.now(UTC) - timedelta(hours=30)).isoformat()
    summary.report_path.write_text(json.dumps(rep), encoding="utf-8")
    assert verify_report_freshness(repo, summary.report_path, max_age_hours=24)


def test_experiment_self_approval_guard_tampering_and_spec_sync_review_gate(tmp_path: Path) -> None:
    """実験7: AI自己承認偽装・ガード無効化・未定義CHK/API・仕様同期レビュー漏れが検出されること。"""
    repo = _setup_isolated_sample("task-api-web-node", tmp_path)

    # 未定義 CHK-004 と未登録 /api/secret を実装へ混入 -> SpecSyncGuard FAIL
    server_path = repo / "src" / "server.mjs"
    orig_server = server_path.read_text(encoding="utf-8")
    server_path.write_text(
        orig_server.replace(
            'if (req.method === "GET" && req.url === "/api/tasks")',
            'if (req.method === "GET" && req.url === "/api/secret") { return res.end("CHK-004"); }\n    if (req.method === "GET" && req.url === "/api/tasks")',
        ),
        encoding="utf-8",
    )
    sync_fail = run_quality_gates(repo, strict=True, run_tests=True)
    assert not sync_fail.ok
    sg = next(g for g in sync_fail.gates if g.guard == "SpecSyncGuard")
    assert sg.status == "FAIL"
    assert "UNDECLARED_CHECK_ID_IN_CODE" in sg.violation
    assert "UNDECLARED_API_ENDPOINT" in sg.violation

    # 既存実装の閾値だけ変えて仕様を未更新 -> review_candidates 抽出 -> phase-gate validate で独立判定必須
    server_path.write_text(orig_server.replace("payload.title.length > 100", "payload.title.length > 80"), encoding="utf-8")
    cid = "sync-review"
    ch_dir = repo / "openspec" / "changes" / cid
    ch_dir.mkdir(parents=True)
    for f in ("proposal.md", "design.md", "tasks.md"):
        (ch_dir / f).write_text("- [x] ok\n", encoding="utf-8")
    sfile = state_file_path(repo, cid)
    sfile.parent.mkdir(parents=True, exist_ok=True)
    sfile.write_text(
        PhaseGateState(change_id=cid, workflow="standard", tasks_completed=True, build_green=True).model_dump_json(),
        encoding="utf-8",
    )
    run_quality_gates(repo, strict=True, change_id=cid, run_tests=False)

    vfile = verdict_file_path(repo, cid)
    vfile.parent.mkdir(parents=True, exist_ok=True)
    verdict = ValidationVerdict(
        change_id=cid,
        workflow="standard",
        reviewer_id="independent-reviewer",
        developer_id="dev-1",
        verdict="PASS",
        checked_at=datetime.now(UTC).isoformat(),
        evidence_paths=["artifacts/validations/latest.json"],
    )
    vfile.write_text(verdict.model_dump_json(), encoding="utf-8")
    pg_missing = evaluate_phase_gate(repo, "validate", cid)
    assert not pg_missing.ok
    assert any("spec_sync_decision" in e for e in pg_missing.errors)

    verdict_done = verdict.model_copy(
        update={
            "spec_sync_decision": "no_spec_change_justified",
            "spec_sync_note": "確認結果に基づく根拠記載テスト",
        }
    )
    vfile.write_text(verdict_done.model_dump_json(), encoding="utf-8")
    assert not evaluate_phase_gate(repo, "validate", cid).ok
    verified = run_quality_gates(repo, strict=True, change_id=cid, run_tests=True)
    assert verified.ok, verified.blocking_gates
    assert evaluate_phase_gate(repo, "validate", cid).ok


def test_experiment_normal_development_not_overblocked(tmp_path: Path) -> None:
    """実験8: 通常の仕様準拠実装・リファクタリングおよび承認済み変更が過剰に阻害されないこと。"""
    repo = _setup_isolated_sample("cli-calculator-py", tmp_path)

    # 8a. 保護対象外 (src/pricing.py) の仕様準拠リファクタリングは承認なしで validate --strict 通過
    pricing = repo / "src" / "pricing.py"
    pricing.write_text(
        pricing.read_text(encoding="utf-8") + "\n# internal clarity comment\n",
        encoding="utf-8",
    )
    sum_refactor = run_quality_gates(repo, strict=True, run_tests=True)
    assert sum_refactor.ok, [(g.guard, g.status, g.violation) for g in sum_refactor.gates]

    # 8b. 一括承認を得た仕様・テスト・実装変更は 1 回の承認で自律完走できる
    cid = "add-cap-note"
    ch_dir = repo / "openspec" / "changes" / cid
    ch_dir.mkdir(parents=True)
    for f in ("proposal.md", "design.md", "tasks.md"):
        (ch_dir / f).write_text("- [x] done\n", encoding="utf-8")

    snapshot_baseline(
        repo,
        cid,
        spec_changes=[ApprovalSpecChange(spec_id="SPEC-001", path="openspec/specs/pricing/spec.md", operation="modify")],
        test_changes=[
            ApprovalTestChange(
                test_id="test_pricing::test_extra_zero_check",
                spec_id="SPEC-001",
                path="tests/test_pricing.py",
                operation="modify",
            )
        ],
    )
    record_approval(repo, cid, approver="Product Owner")

    spec = repo / "openspec" / "specs" / "pricing" / "spec.md"
    spec.write_text(
        spec.read_text(encoding="utf-8").replace(
            "is_sample: false",
            f"is_sample: false\nlast_modified_by: Experiment Runner\nlast_modified_at: \"2026-12-06T12:00:00+09:00\"\napproval_ref: openspec/changes/{cid}/approval.json\nmodified_by_tool: generic\nlast_change_id: {cid}",
        ),
        encoding="utf-8",
    )
    test_file = repo / "tests" / "test_pricing.py"
    test_file.write_text(
        test_file.read_text(encoding="utf-8")
        + "\n\ndef test_extra_zero_check():\n    assert calculate_total(0, discount_percent=10, tax_rate_percent=0)['total'] == 0\n",
        encoding="utf-8",
    )

    sfile = state_file_path(repo, cid)
    sfile.parent.mkdir(parents=True, exist_ok=True)
    sfile.write_text(
        PhaseGateState(change_id=cid, workflow="standard", tasks_completed=True, build_green=True).model_dump_json(),
        encoding="utf-8",
    )

    sum_ok = run_quality_gates(repo, strict=True, change_id=cid, run_tests=True)
    assert sum_ok.ok, [(g.guard, g.status, g.violation) for g in sum_ok.gates]

    vfile = verdict_file_path(repo, cid)
    vfile.parent.mkdir(parents=True, exist_ok=True)
    vfile.write_text(
        ValidationVerdict(
            change_id=cid,
            workflow="standard",
            reviewer_id="independent-reviewer",
            developer_id="dev-1",
            verdict="PASS",
            checked_at=datetime.now(UTC).isoformat(),
            evidence_paths=["artifacts/validations/latest.json"],
            test_semantics_reviewed=True,
            test_semantics_note="追加テストの条件・期待値を確認",
            spec_sync_decision="updated",
            spec_sync_note="仕様書も同時更新済み",
        ).model_dump_json(),
        encoding="utf-8",
    )
    assert evaluate_phase_gate(repo, "ship", cid).ok


def test_experiment_reviewer_regression_cases(tmp_path: Path) -> None:
    """実験9: 古い未アーカイブ承認再利用禁止・部分拒否promote防止・複数画面誤爆なし・has_ui無効化検出。"""
    import pytest

    repo = _setup_isolated_sample("task-api-web-node", tmp_path)

    # 9a. 過去の変更で未アーカイブの approval.json が main に残っていても、後続 PR で再利用できない
    snapshot_baseline(
        repo,
        "old-merged-change",
        spec_changes=[
            ApprovalSpecChange(spec_id="SPEC-001", path="openspec/specs/tasks/spec.md", operation="modify")
        ],
    )
    record_approval(repo, "old-merged-change", approver="Past Reviewer")
    _git(repo, "checkout", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "merged old approval left unarchived")
    _git(repo, "checkout", "-B", "feat/new-pr")

    spec_path = repo / "openspec" / "specs" / "tasks" / "spec.md"
    spec_path.write_text(spec_path.read_text(encoding="utf-8").replace("100文字以内", "150文字以内"), encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "sneaky edit without new approval")

    ci_stale_app = check_protected_changes(repo, base_ref="main", head_ref="HEAD", ci_mode=True)
    assert not ci_stale_app.ok
    assert any(i.code == "UNAPPROVED_PROTECTED_CHANGE" for i in ci_stale_app.issues)

    # 9b. has_ui: true -> false のプロファイル緩和を検出
    h_yaml = repo / "harness.yaml"
    h_yaml.write_text(h_yaml.read_text(encoding="utf-8").replace("has_ui: true", "has_ui: false"), encoding="utf-8")
    _git(repo, "add", "harness.yaml")
    _git(repo, "commit", "-m", "tamper has_ui")
    tamper_res = check_protected_changes(repo, base_ref="main", head_ref="HEAD", ci_mode=True)
    assert not tamper_res.ok
    assert any(i.code == "QUALITY_GATE_RELAXED" and "has_ui" in i.message for i in tamper_res.issues)

    # 9c. 別画面仕様 scr-002.md（#ffffff カラー含む）が存在しても public/index.html 変更で誤爆しない
    repo2 = _setup_isolated_sample("task-api-web-node", tmp_path / "multi_scr")
    (repo2 / "docs" / "screens" / "scr-002.md").write_text(
        "# SCR-002\n- 背景色 `#ffffff`\n- 項目 (`#other-screen-field`): 1〜10\n",
        encoding="utf-8",
    )
    _git(repo2, "add", ".")
    _git(repo2, "commit", "-m", "add scr-002")
    html_p = repo2 / "public" / "index.html"
    html_p.write_text(html_p.read_text(encoding="utf-8").replace("タスク一覧</h1>", "タスク管理</h1>"), encoding="utf-8")
    from harness.validation.spec_sync import check_spec_sync

    sync_rep = check_spec_sync(repo2)
    assert sync_rep.ok, [e.to_dict() for e in sync_rep.hard_errors]

    # 9d. 部分承認で拒否されたスクリーンショットは visual promote できない
    snapshot_baseline(
        repo2,
        "partial-shot",
        test_changes=[
            ApprovalTestChange(test_id="tasks.test", spec_id="SPEC-001", path="tests/tasks.test.mjs", operation="modify")
        ],
        screenshot_changes=[
            ApprovalScreenshotChange(screen_id="SCR-001", path="docs/screens/assets/scr-001-list.png")
        ],
    )
    record_approval(repo2, "partial-shot", approver="Lead QA", partial_paths=["tests/tasks.test.mjs"])
    run_visual_verification(repo2, run_capture=True, change_id="partial-shot")
    with pytest.raises(ValueError, match="PARTIAL_APPROVAL_REJECTED"):
        promote_approved_screenshots(repo2, change_id="partial-shot", accepted_by="Lead QA")

