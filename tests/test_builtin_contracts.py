"""Public behavior of the built-in workflow, recovery and manifest commands."""

import json
from pathlib import Path

import pytest

from harness.adapters.agent_tools import sync_all_tools
from harness.core.config import load_external_sources, load_project_profile, load_workflows
from harness.core.models import PhaseGateState, ValidationVerdict
from harness.guards.integrity import (
    generate_integrity_manifest,
    verify_integrity_manifest,
)
from harness.installation.installer import init_project, update_project
from harness.reporting.portal_builder import _write_mkdocs_config
from harness.validation.reverse_spec import build_code_graph, compare_code_graphs, next_spec_id
from harness.validation.spec_validator import check_specs, validate_evidence_reference
from harness.workflow.phase_gate import (
    evaluate_phase_gate,
    record_repair_attempt,
    state_file_path,
    verdict_file_path,
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "harness.yaml").write_text(
        "schema_version: 1\nproject: {name: demo, type: cli, languages: [python]}\n"
        "paths: {source_roots: [src]}\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "openspec/specs").mkdir(parents=True)
    return tmp_path


def test_graph_and_diff(project: Path) -> None:
    files = {
        "a.py": "class A:\n    async def run(self): pass\n",
        "b.ts": "export const load = async () => 1;\nrouter.get('/old', load)\n",
        "c.go": "type User struct {}\nfunc (u User) Save() {}\n",
        "d.cs": "public record Request(int Id);\n",
        "e.txt": "hello\n",
    }
    for name, source in files.items():
        (project / "src" / name).write_text(source, encoding="utf-8")
    (project / "src/img").write_bytes(b"a\0b")
    (project / "src/dist").mkdir()
    (project / "src/dist/b.js").write_bytes(b"function ignored() {}")
    old = build_code_graph(project)
    assert json.loads((project / "recovery/code-graph.json").read_text(encoding="utf-8")) == old
    assert old["project"] == "demo"
    assert old["totals"] == {"modules": 5, "total_lines": 8, "total_symbols": 6}
    assert old["modules"][1] == {
        "path": "src/b.ts",
        "extension": ".ts",
        "line_count": 2,
        "symbols": ["load"],
        "routes": ["/old"],
        "spec_status": "observed_unextracted",
    }
    (project / "src/b.ts").write_bytes(b"function fetchData() {}\napp.post('/new', fetchData)")
    diff = compare_code_graphs(old, build_code_graph(project, project / "other.json"))
    assert diff["shared_symbols"] == ["A", "Request", "Save", "User", "run"]
    assert diff["only_in_legacy_symbols"] == ["load"]
    assert diff["only_in_target_symbols"] == ["fetchData"]
    assert diff["only_in_legacy_routes"] == ["/old"]
    assert diff["only_in_target_routes"] == ["/new"]
    assert len(diff["classification_categories"]) == 8


def test_spec_number_and_citations(project: Path) -> None:
    assert next_spec_id(project) == "SPEC-001"
    (project / "src/a").write_bytes(b"one\ntwo\n")
    specs = project / "openspec/specs"
    (specs / "spec.md").write_text(
        "---\nfeature_id: FEAT-001\nspec_id: SPEC-999\ntitle: Demo\nstatus: approved\n"
        "evidence: ['src/a:2']\n---\n### Requirement: Demo\n#### Scenario: Read\n"
        "**WHEN** ready **THEN** read\nUNKNOWN UNKNOWN_FLAG 未確定 要確認\n",
        encoding="utf-8",
    )
    assert next_spec_id(project) == "SPEC-1000"
    assert next_spec_id(project, "API") == "API-001"
    report, _ = check_specs(project)
    assert report.unknown_count == 3
    assert "APPROVED_WITH_UNKNOWN" in {issue.code for issue in report.issues}
    assert validate_evidence_reference(project, "src/a:2") is None
    for invalid in ("src/a:3", "src/a:0", "src/a", "../a:1", "missing:1"):
        assert validate_evidence_reference(project, invalid)


def test_manifest_checks_membership_and_digest(project: Path) -> None:
    manifest, size, digest = generate_integrity_manifest(project)
    assert size == 1
    line = manifest.read_text(encoding="utf-8")
    assert verify_integrity_manifest(project).manifest_digest == digest
    for content in ("# empty\n", line + line, line.replace("harness.yaml", "../outside"), "bad"):
        manifest.write_text(content, encoding="utf-8")
        assert not verify_integrity_manifest(project).ok
    manifest.write_text(line.replace("  ", " *"), encoding="utf-8")
    assert verify_integrity_manifest(project).ok
    (project / "AGENTS.md").write_bytes(b"extra")
    assert not verify_integrity_manifest(project).ok


def test_phase_requirements(project: Path) -> None:
    cid = "abc"
    assert evaluate_phase_gate(project, "recon", cid).warnings
    assert not evaluate_phase_gate(project, "approval", cid).ok
    plan = project / "openspec/changes" / cid
    plan.mkdir(parents=True)
    for name in ("proposal", "design", "tasks"):
        (plan / f"{name}.md").write_bytes(b"plan")
    assert evaluate_phase_gate(project, "approval", cid).ok
    assert not evaluate_phase_gate(project, "resume", cid).ok
    state = state_file_path(project, cid)
    state.parent.mkdir(parents=True)
    state.write_text(PhaseGateState(change_id=cid).model_dump_json(), encoding="utf-8")
    assert evaluate_phase_gate(project, "recover", cid).ok
    assert evaluate_phase_gate(project, "resume", cid).ok
    assert not evaluate_phase_gate(project, "build", cid).ok


def test_legacy_settings_and_optional_services(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = project / "harness.yaml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + "external_oss: {superpowers: true, specship: true, reverse_spec_flow: true, gstack: true}\n",
        encoding="utf-8",
    )
    profile = load_project_profile(project)
    assert "superpowers" not in profile.external_oss.model_dump()
    monkeypatch.setattr(
        "harness.validation.spec_validator.run_openspec_cli_validate",
        lambda root: pytest.fail("Unexpected external CLI"),
    )
    assert check_specs(project)[0].openspec_cli_status == "skipped"
    target = project / "portal.yml"
    _write_mkdocs_config(target, profile, project, project / "site", False)
    assert "unpkg.com" not in target.read_text(encoding="utf-8")
    profile.external_oss.mermaid_cdn = True
    _write_mkdocs_config(target, profile, project, project / "site", False)
    assert "unpkg.com/mermaid" in target.read_text(encoding="utf-8")
    legacy = project / ".harness/workflows"
    legacy.mkdir(parents=True)
    (legacy / "custom.yaml").write_bytes(b"stages: [{specship_phase: plan}]")
    assert load_workflows(project)["custom"]["stages"] == [{"phase": "plan"}]


def test_managed_skills_update_without_companions(project: Path) -> None:
    assert init_project(project, dry_run=False).ok
    config = project / ".harness/config/external-sources.yaml"
    config.write_bytes(b"schema_version: 1\nsources: []\n")
    old = project / ".agents/skills/bugfix/SKILL.md"
    old.write_bytes(b"legacy")
    assert not update_project(project, dry_run=False, approve_guard_update=False).ok
    assert old.read_bytes() == b"legacy"
    assert update_project(project, dry_run=False, approve_guard_update=True).ok
    assert sync_all_tools(project, check_only=True).ok
    skills = sorted((project / ".agents/skills").glob("*/SKILL.md"))
    assert len(skills) == 16
    for directory in (
        ".agents/skills",
        ".cursor/skills",
        ".harness/agents",
        ".harness/workflows",
        ".harness/rules",
    ):
        for path in (project / directory).rglob("*"):
            if path.is_file():
                content = path.read_text(encoding="utf-8").casefold()
                for name in ("superpowers", "specship", "reverse-spec-flow", "gstack"):
                    assert name not in content, path
    sources = load_external_sources(project).sources
    assert {source.id for source in sources} == {"openspec", "mkdocs-material", "mermaid"}
    assert all(
        source.dependency_type == "optional" and source.distribution_mode == "external_dependency"
        for source in sources
    )
    available = {path.parent.name for path in skills}
    for workflow in load_workflows(project).values():
        for stage in workflow.get("stages", []):
            assert set(stage.get("skills", ())) <= available


def test_resume_refuses_exhausted_issue_or_corrupt_state(project: Path) -> None:
    plan = project / "openspec/changes/abc"
    plan.mkdir(parents=True)
    for doc in ("design", "tasks", "proposal"):
        (plan / f"{doc}.md").touch()
    for _ in range(2):
        record_repair_attempt(project, "abc", "issue")
    with pytest.raises(ValueError, match="SAME_ISSUE"):
        record_repair_attempt(project, "abc", "issue")
    assert not evaluate_phase_gate(project, "resume", "abc").ok
    state_file_path(project, "abc").write_bytes(b"{")
    assert not evaluate_phase_gate(project, "resume", "abc").ok


def test_release_rejects_wrong_review_and_invalid_reports(project: Path) -> None:
    cid = "abc"
    plan = project / "openspec/changes" / cid
    plan.mkdir(parents=True)
    for doc in ("design", "tasks", "proposal"):
        (plan / f"{doc}.md").touch()
    state = state_file_path(project, cid)
    state.parent.mkdir(parents=True)
    state.write_text(
        PhaseGateState(change_id=cid, build_green=True, tasks_completed=True).model_dump_json()
    )
    path = verdict_file_path(project, cid)
    path.parent.mkdir(parents=True)
    review = ValidationVerdict(
        change_id=cid,
        workflow="fast",
        developer_id="dev",
        reviewer_id="other",
        checked_at="now",
        evidence_paths=["result"],
        verdict="PASS",
    )
    path.write_text(review.model_dump_json())
    assert not evaluate_phase_gate(project, "ship", cid).ok
    review.workflow = "standard"
    path.write_text(review.model_dump_json())
    assert any("品質ゲート未実行" in e for e in evaluate_phase_gate(project, "ship", cid).errors)
    report = project / "artifacts/reports/spec-sync-latest.json"
    report.parent.mkdir(parents=True)
    report.write_bytes(b"{")
    assert any("不正" in e for e in evaluate_phase_gate(project, "ship", cid).errors)
    report.write_bytes(b'{"ok":true,"review_candidates":[]}')
    pointer = project / "artifacts/validations/latest.json"
    pointer.parent.mkdir(parents=True)
    pointer.write_bytes(b'{"report_path":"../elsewhere"}')
    assert not evaluate_phase_gate(project, "ship", cid).ok
