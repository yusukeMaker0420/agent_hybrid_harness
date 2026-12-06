"""承認ガード・保護対象変更・多言語テスト劣化検出テストスイート。

@file tests/test_approval_and_guards.py
@description 一括承認、未承認変更、範囲外変更、承認後改ざん、AI自己承認禁止、
    部分承認、追加承認、テスト無効化/アサーション削減/弱アサーション、
    正式画像無断更新、品質ゲート緩和、ガード改変、変更者メタデータを検証する。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.approval.guard import check_protected_changes
from harness.approval.manager import (
    record_additional_approval,
    record_approval,
    snapshot_baseline,
)
from harness.core.models import (
    ApprovalScreenshotChange,
    ApprovalSpecChange,
    ApprovalTestChange,
)


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True)
    assert proc.returncode == 0, f"git {args} failed: {proc.stderr}"


def _init_git_repo(tmp_path: Path, *, set_user: bool = True) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    if set_user:
        _git(repo, "config", "user.name", "Test Engineer")
        _git(repo, "config", "user.email", "test@example.invalid")

    (repo / "harness.yaml").write_text(
        """schema_version: 1
project:
  name: demo-repo
  type: cli
  languages: [python]
  has_ui: true
gates:
  fail_on_zero_tests: true
approval_guard:
  enabled: true
  require_batch_approval: true
  forbid_self_approval: true
  require_git_user_name: true
  require_spec_attribution_on_modify: true
""",
        encoding="utf-8",
    )
    (repo / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        "def test_add():\n    assert 1 + 1 == 2\n\ndef test_sub():\n    assert 3 - 1 == 2\n",
        encoding="utf-8",
    )
    (repo / "openspec" / "specs" / "core").mkdir(parents=True)
    (repo / "openspec" / "specs" / "core" / "spec.md").write_text(
        """---
feature_id: FEAT-001
spec_id: SPEC-001
title: 加算機能
status: approved
evidence:
  - src/app.py:1
tests:
  - test_app::test_add
---
# SPEC-001

### Requirement: 加算
加算を返す。

#### Scenario: 正常加算
- **WHEN** 1 と 2 を渡す
- **THEN** 3 を返す
""",
        encoding="utf-8",
    )
    (repo / "docs" / "screens" / "assets").mkdir(parents=True)
    (repo / "docs" / "screens" / "assets" / "scr-001.png").write_bytes(b"\x89PNG\r\n\x1a\nBASE")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    return repo


def test_unapproved_spec_and_test_change_blocked(tmp_path: Path) -> None:
    """承認なしで仕様・テストを変更した場合に機械的に検出されること。"""
    repo = _init_git_repo(tmp_path)
    (repo / "tests" / "test_app.py").write_text(
        "def test_add():\n    assert 1 + 2 == 3\n\ndef test_sub():\n    assert 3 - 1 == 2\n",
        encoding="utf-8",
    )
    res = check_protected_changes(repo)
    assert not res.ok
    assert any(i.code == "UNAPPROVED_PROTECTED_CHANGE" for i in res.issues)


def test_unapproved_screenshot_and_guard_modification_blocked(tmp_path: Path) -> None:
    """正式画像およびガードファイル（AGENTS.md）の無断変更が検出されること。"""
    repo = _init_git_repo(tmp_path)
    (repo / "docs" / "screens" / "assets" / "scr-001.png").write_bytes(b"\x89PNG\r\n\x1a\nMODIFIED")
    (repo / "AGENTS.md").write_text("# Tampered\n", encoding="utf-8")

    res = check_protected_changes(repo)
    assert not res.ok
    codes = {i.code for i in res.issues}
    assert "UNAPPROVED_SCREENSHOT_CHANGE" in codes
    assert "UNAPPROVED_PROTECTED_CHANGE" in codes


def test_batch_approval_passes_and_out_of_scope_fails(tmp_path: Path) -> None:
    """一括承認済みの範囲内変更は通過し、承認範囲外の変更はブロックされること。"""
    repo = _init_git_repo(tmp_path)
    snapshot_baseline(
        repo,
        "add-mul",
        spec_changes=[ApprovalSpecChange(spec_id="SPEC-001", path="openspec/specs/core/spec.md", operation="modify")],
        test_changes=[
            ApprovalTestChange(
                test_id="test_app::test_add",
                spec_id="SPEC-001",
                path="tests/test_app.py",
                operation="modify",
                after_condition="1+1==2",
                after_expectation="2",
            )
        ],
        screenshot_changes=[
            ApprovalScreenshotChange(screen_id="SCR-001", path="docs/screens/assets/scr-001.png")
        ],
    )
    record_approval(repo, "add-mul", approver="Alice Reviewer", approval_source="human_cli")

    # 承認済み範囲の仕様更新（必須変更者メタデータあり）
    (repo / "openspec" / "specs" / "core" / "spec.md").write_text(
        """---
feature_id: FEAT-001
spec_id: SPEC-001
title: 加算機能
status: approved
evidence:
  - src/app.py:1
tests:
  - test_app::test_add
last_modified_by: Test Engineer
last_modified_at: "2026-12-06T12:00:00+09:00"
approval_ref: openspec/changes/add-mul/approval.json
modified_by_tool: generic
last_change_id: add-mul
---
# SPEC-001

### Requirement: 加算
加算を返す。

#### Scenario: 正常加算
- **WHEN** 1 と 2 を渡す
- **THEN** 3 を返す
""",
        encoding="utf-8",
    )
    (repo / "docs" / "screens" / "assets" / "scr-001.png").write_bytes(b"\x89PNG\r\n\x1a\nUPDATED")

    res_ok = check_protected_changes(repo, change_id="add-mul")
    assert res_ok.ok, res_ok.errors

    # 承認対象外のテストメソッド（test_sub）を変更すると OUT_OF_APPROVAL_SCOPE
    (repo / "tests" / "test_app.py").write_text(
        "def test_add():\n    assert 1 + 1 == 2\n\ndef test_sub():\n    assert 4 - 1 == 3\n",
        encoding="utf-8",
    )
    res_oos = check_protected_changes(repo, change_id="add-mul")
    assert not res_oos.ok
    assert any(i.code == "OUT_OF_APPROVAL_SCOPE" for i in res_oos.issues)


def test_self_approval_and_tampering_rejected(tmp_path: Path) -> None:
    """AI自己承認の拒否、および承認後の approval.json 改ざん検出を確認する。"""
    repo = _init_git_repo(tmp_path)
    _, app_path = snapshot_baseline(
        repo,
        "sec-check",
        test_changes=[ApprovalTestChange(test_id="test_app", spec_id="SPEC-001", path="tests/test_app.py", operation="modify")],
    )
    for bad_approver in ("ai", "agent", "Antigravity", "orchestrator", "subagent-1", ""):
        with pytest.raises(ValueError, match="SELF_APPROVAL_FORBIDDEN"):
            record_approval(repo, "sec-check", approver=bad_approver)

    record_approval(repo, "sec-check", approver="Human Owner")

    # 承認後に approved_paths を不正改ざん
    raw = json.loads(app_path.read_text(encoding="utf-8"))
    raw["approved_paths"].append("AGENTS.md")
    app_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    (repo / "AGENTS.md").write_text("# Sneaky\n", encoding="utf-8")
    res = check_protected_changes(repo, change_id="sec-check")
    assert not res.ok
    assert any(i.code == "APPROVAL_TAMPERED" for i in res.issues)


def test_partial_and_additional_approval_flows(tmp_path: Path) -> None:
    """部分承認で除外されたパスを拒否し、追加承認後に許可へ遷移することを確認する。"""
    repo = _init_git_repo(tmp_path)
    snapshot_baseline(
        repo,
        "partial-demo",
        test_changes=[ApprovalTestChange(test_id="test_app", spec_id="SPEC-001", path="tests/test_app.py", operation="modify")],
        allowed_extra_paths=["AGENTS.md"],
    )
    rec, _ = record_approval(
        repo,
        "partial-demo",
        approver="Human Lead",
        partial_paths=["tests/test_app.py"],
    )
    assert rec.status == "partially_approved"
    assert "AGENTS.md" in rec.rejected_paths

    (repo / "AGENTS.md").write_text("# Changed without approval\n", encoding="utf-8")
    res_blocked = check_protected_changes(repo, change_id="partial-demo")
    assert not res_blocked.ok
    assert any(i.code == "OUT_OF_APPROVAL_SCOPE" for i in res_blocked.issues)

    # 追加承認を記録すると通過する
    rec2, _ = record_additional_approval(
        repo,
        "partial-demo",
        approver="Human Lead",
        added_extra_paths=["AGENTS.md"],
        approval_note="追加調査により AGENTS.md 更新を承認",
    )
    assert len(rec2.revisions) == 2
    assert rec2.status == "approved"
    res_ok = check_protected_changes(repo, change_id="partial-demo")
    assert res_ok.ok, res_ok.errors


def test_test_weakening_skip_assertion_removal_and_gate_relaxation_detected(tmp_path: Path) -> None:
    """承認済みテスト変更でも skip 追加・弱アサーション・アサーション削除・ゲート緩和は検出されること。"""
    repo = _init_git_repo(tmp_path)
    snapshot_baseline(
        repo,
        "weaken-test",
        test_changes=[ApprovalTestChange(test_id="test_app", spec_id="SPEC-001", path="tests/test_app.py", operation="modify")],
        allowed_extra_paths=["harness.yaml"],
    )
    record_approval(repo, "weaken-test", approver="Human QA")

    # テストを skip + assert True へ劣化させ、さらに harness.yaml のゲートを false に緩和
    (repo / "tests" / "test_app.py").write_text(
        "import pytest\n@pytest.mark.skip(reason='lazy')\ndef test_add():\n    assert True\n\ndef test_sub():\n    pass\n",
        encoding="utf-8",
    )
    yaml_text = (repo / "harness.yaml").read_text(encoding="utf-8").replace(
        "fail_on_zero_tests: true", "fail_on_zero_tests: false"
    )
    (repo / "harness.yaml").write_text(yaml_text, encoding="utf-8")

    res = check_protected_changes(repo, change_id="weaken-test")
    assert not res.ok
    codes = {i.code for i in res.issues}
    assert "TEST_SKIPPED" in codes
    assert "EXPECTATION_WEAKENED" in codes
    assert "ASSERTION_REMOVED" in codes
    assert "QUALITY_GATE_RELAXED" in codes
