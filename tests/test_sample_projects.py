"""独立合成サンプルプロジェクト（Python CLI / Node.js Web+API+SQLite）の汎用性検証テスト。

@file tests/test_sample_projects.py
@description 異なる言語・異なる特性の2種類のサンプルプロジェクトを隔離一時ディレクトリへコピーし、
    init・sync・spec-check・test・trace・validate --strict・docs-build --strict・承認ガードの
    一連の動作が Core 言語非依存で完走することを検証する。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from harness.installation.installer import init_project
from harness.reporting.portal_builder import build_portal
from harness.validation.quality_gate import run_quality_gates

REPO_ROOT = Path(__file__).resolve().parents[1]


def _copy_sample_as_git_repo(sample_name: str, tmp_path: Path) -> Path:
    src = REPO_ROOT / "examples" / sample_name
    dst = tmp_path / sample_name
    shutil.copytree(src, dst)
    subprocess.run(["git", "init"], cwd=str(dst), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Sample Tester"], cwd=str(dst), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "tester@example.invalid"], cwd=str(dst), check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(dst), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial sample"], cwd=str(dst), check=True, capture_output=True)
    return dst


def test_python_cli_sample_end_to_end(tmp_path: Path) -> None:
    """UI・DBなし Python CLI サンプルで init / validate --strict / docs-build が通過し、UI/DBは NOT_APPLICABLE になること。"""
    sample = _copy_sample_as_git_repo("cli-calculator-py", tmp_path)
    init_rep = init_project(sample, dry_run=False)
    assert init_rep.ok
    subprocess.run(["git", "add", "."], cwd=str(sample), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "install harness"], cwd=str(sample), check=True, capture_output=True)

    summary = run_quality_gates(sample, strict=True, run_tests=True)
    assert summary.ok, [(g.guard, g.status, g.violation) for g in summary.gates]

    gate_map = {g.guard: g.status for g in summary.gates}
    assert gate_map["SpecGuard"] == "PASS"
    assert gate_map["TestExecutionGuard"] == "PASS"
    assert gate_map["TraceabilityGuard"] == "PASS"
    assert gate_map["DataContractGuard"] == "NOT_APPLICABLE"
    assert gate_map["ScreenshotGuard"] == "NOT_APPLICABLE"

    portal_ok, msg = build_portal(sample, strict=True, run_mkdocs=True)
    assert portal_ok, msg
    assert (sample / "site" / "index.html").is_file()


def test_node_web_api_sqlite_sample_end_to_end(tmp_path: Path) -> None:
    """UI・REST API・SQLite を持つ Node.js サンプルで Core が言語非依存に全ゲート・ポータルを通過すること。"""
    sample = _copy_sample_as_git_repo("task-api-web-node", tmp_path)
    init_rep = init_project(sample, dry_run=False)
    assert init_rep.ok
    subprocess.run(["git", "add", "."], cwd=str(sample), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "install harness"], cwd=str(sample), check=True, capture_output=True)

    summary = run_quality_gates(sample, strict=True, run_tests=True)
    assert summary.ok, [(g.guard, g.status, g.violation) for g in summary.gates]

    gate_map = {g.guard: g.status for g in summary.gates}
    assert gate_map["SpecGuard"] == "PASS"
    assert gate_map["TestExecutionGuard"] == "PASS"
    assert gate_map["TraceabilityGuard"] == "PASS"
    assert gate_map["DataContractGuard"] == "PASS"
    assert gate_map["ScreenshotGuard"] == "PASS"
    assert (sample / "artifacts" / "screenshots" / "visual-report.json").is_file()

    portal_ok, msg = build_portal(sample, strict=True, run_mkdocs=True)
    assert portal_ok, msg
    assert (sample / "site" / "screens" / "scr-001" / "index.html").is_file()
