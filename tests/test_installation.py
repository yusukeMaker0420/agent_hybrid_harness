"""インストール（init）・更新（update）・撤去（uninstall）・同期テストスイート。

@file tests/test_installation.py
@description 新規導入、既存設定の保護とバックアップ、ドライラン、複数回実行の冪等性、
    更新時の固有設定・個人設定保護とガード更新承認要求、撤去時の本体/仕様/テスト保護、
    およびスキル同期・SHA-256 整合性マニフェスト（空マニフェスト Fail-Closed）を検証する。
"""

from __future__ import annotations

from pathlib import Path

from harness.adapters.agent_tools import sync_all_tools
from harness.guards.integrity import MANIFEST_REL_PATH, verify_integrity_manifest
from harness.installation.installer import (
    MARKER_BEGIN,
    init_project,
    uninstall_project,
    update_project,
)


def _create_existing_project(tmp_path: Path) -> Path:
    proj = tmp_path / "existing_app"
    proj.mkdir()
    (proj / "pyproject.toml").write_text('[project]\nname = "existing-app"\n', encoding="utf-8")
    (proj / "src").mkdir()
    (proj / "src" / "app.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    (proj / "tests").mkdir()
    (proj / "tests" / "test_app.py").write_text("def test_hello():\n    assert True is not False\n", encoding="utf-8")
    (proj / "AGENTS.md").write_text("# Existing Team Rules\n- Keep our team style.\n", encoding="utf-8")
    (proj / "openspec" / "specs" / "hello").mkdir(parents=True)
    (proj / "openspec" / "specs" / "hello" / "spec.md").write_text("# Official Spec\n", encoding="utf-8")
    return proj


def test_dry_run_makes_no_changes_and_detects_conflicts(tmp_path: Path) -> None:
    """--dry-run では一切ファイルを書き込まず、既存 AGENTS.md との競合を事前報告すること。"""
    proj = _create_existing_project(tmp_path)
    original_agents = (proj / "AGENTS.md").read_text(encoding="utf-8")

    rep = init_project(proj, dry_run=True)
    assert rep.ok
    assert any("AGENTS.md" in c for c in rep.conflicts)
    assert not (proj / "harness.yaml").exists()
    assert not (proj / ".harness").exists()
    assert (proj / "AGENTS.md").read_text(encoding="utf-8") == original_agents


def test_init_idempotency_backup_sync_and_integrity(tmp_path: Path) -> None:
    """導入で既存AGENTS.mdを保持・バックアップし、再導入しても重複せず、sync/integrity が通過すること。"""
    proj = _create_existing_project(tmp_path)

    rep1 = init_project(proj, dry_run=False)
    assert rep1.ok
    assert rep1.backup_dir is not None
    assert (proj / "harness.yaml").is_file()
    assert (proj / ".cursor" / "rules" / "00-guarded-harness.mdc").is_file()
    assert (proj / ".github" / "workflows" / "guarded-harness-gate.yml").is_file()

    agents_text = (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert "Keep our team style." in agents_text
    assert agents_text.count(MARKER_BEGIN) == 1

    # 2回目の init で重複ブロックが増えないこと（冪等性）
    rep2 = init_project(proj, dry_run=False)
    assert rep2.ok
    agents_text2 = (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert agents_text2.count(MARKER_BEGIN) == 1

    # sync --check と SHA-256 整合性検証が PASS
    assert sync_all_tools(proj, check_only=True).ok
    assert verify_integrity_manifest(proj).ok

    # 空マニフェストは Fail-Closed
    (proj / MANIFEST_REL_PATH).write_text("\n", encoding="utf-8")
    assert not verify_integrity_manifest(proj).ok


def test_update_preserves_project_and_local_configs_and_requires_guard_approval(tmp_path: Path) -> None:
    """update で固有設定・個人モデル・仕様を保護し、ガード変更時は明示承認フラグを要求すること。"""
    proj = _create_existing_project(tmp_path)
    init_project(proj, dry_run=False)

    custom_profile = (proj / "harness.yaml").read_text(encoding="utf-8") + "\n# custom project note\n"
    (proj / "harness.yaml").write_text(custom_profile, encoding="utf-8")
    (proj / ".harness" / "models.local.yaml").write_text("default_tool: cursor\n", encoding="utf-8")

    # ガード規範ファイルを旧版に見立てて改変
    rule_file = proj / ".harness" / "rules" / "security.md"
    rule_file.write_text("# Old security rule\n", encoding="utf-8")

    # 明示承認なしだと停止
    blocked = update_project(proj, dry_run=False, approve_guard_update=False)
    assert not blocked.ok
    assert ".harness/rules/security.md" in blocked.conflicts

    # 承認付きで更新実行
    updated = update_project(proj, dry_run=False, approve_guard_update=True)
    assert updated.ok
    assert "# custom project note" in (proj / "harness.yaml").read_text(encoding="utf-8")
    assert "default_tool: cursor" in (proj / ".harness" / "models.local.yaml").read_text(encoding="utf-8")
    assert (proj / "openspec" / "specs" / "hello" / "spec.md").read_text(encoding="utf-8") == "# Official Spec\n"


def test_uninstall_removes_only_harness_and_protects_project(tmp_path: Path) -> None:
    """uninstall でハーネス追加物のみ撤去し、プロジェクト本体・仕様・テスト・元AGENTS.mdを保護すること。"""
    proj = _create_existing_project(tmp_path)
    init_project(proj, dry_run=False)

    rep = uninstall_project(proj, dry_run=False, remove_profile=False)
    assert rep.ok

    # プロジェクト本体・正式仕様・テスト・harness.yaml は残る
    assert (proj / "src" / "app.py").is_file()
    assert (proj / "tests" / "test_app.py").is_file()
    assert (proj / "openspec" / "specs" / "hello" / "spec.md").is_file()
    assert (proj / "harness.yaml").is_file()

    # 元 AGENTS.md のユーザー記述は保持され、ハーネスブロックだけ消えている
    agents_after = (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert "Keep our team style." in agents_after
    assert MARKER_BEGIN not in agents_after

    # ハーネス管理ファイルは撤去されている
    assert not (proj / ".harness" / "install-manifest.json").exists()
    assert not (proj / ".cursor" / "skills").exists()
    assert not (proj / ".github" / "workflows" / "guarded-harness-gate.yml").exists()


def test_init_new_project_uses_unified_docs_layout(tmp_path: Path) -> None:
    """新規プロジェクトへ init した際に harness.yaml・AGENTS.md・各エージェント定義が docs/ 配下を参照すること。"""
    proj = tmp_path / "new_web_app"
    proj.mkdir()
    (proj / "package.json").write_text(
        '{"name":"new-web-app","dependencies":{"react":"18.0.0","express":"4.0.0"},"scripts":{"test":"node --test"}}',
        encoding="utf-8",
    )
    (proj / "src").mkdir()
    (proj / "src" / "index.js").write_text("console.log('hi');\n", encoding="utf-8")

    rep = init_project(proj, dry_run=False)
    assert rep.ok
    assert (proj / "docs" / "specs").is_dir()
    assert (proj / "docs" / "changes").is_dir()
    assert not (proj / "openspec").exists()

    profile_text = (proj / "harness.yaml").read_text(encoding="utf-8")
    assert "specs_dir: docs/specs" in profile_text
    assert "changes_dir: docs/changes" in profile_text
    assert "screens_dir: docs/screens" in profile_text
    assert "contracts_dir: docs/contracts" in profile_text

    agents_text = (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert "`docs/specs/`" in agents_text
    assert "`docs/changes/`" in agents_text
    assert "`docs/screens/`" in agents_text
    assert "`docs/contracts/`" in agents_text
    assert "openspec/" not in agents_text

    spec_agent = (proj / ".harness" / "agents" / "spec-agent.yaml").read_text(encoding="utf-8")
    assert "docs/specs/" in spec_agent
    assert "docs/changes/" in spec_agent
    assert "docs/contracts/" in spec_agent
    assert "openspec/" not in spec_agent
