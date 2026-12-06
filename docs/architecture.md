# Architecture & Inheritance Reference (`docs/architecture.md`)

## 1. Layered Architecture & Dependency Boundaries

`guarded-ai-dev-harness` separates technology-agnostic governance (`Core`) from AI tool formats (`Agent Tool Adapters`) and project/stack execution (`Project Profiles` + `Technology Adapters`).

```mermaid
flowchart TD
    User["Human Developer / PM"] --> CLI["CLI (src/harness/cli)"]
    Agent["AI Agent (Antigravity / Codex / Cursor)"] --> AgentCfg["Agent Config (AGENTS.md, agents/, skills/, workflows/, rules/)"]
    AgentCfg --> ToolAdapters["Agent Tool Adapters (adapters/agent_tools.py)"]
    CLI --> Core["Core Governance Engine"]
    subgraph Core["Core (Zero Stack Dependencies)"]
        Models["core/ (models, config, paths, git_ops, profile_detector)"]
        Approval["approval/ (manager, guard)"]
        Guards["guards/ (integrity, safety)"]
        Workflow["workflow/ (router, phase_gate, engine)"]
        Validation["validation/ (spec, traceability, contract, visual, quality_gate, reverse_spec)"]
        Reporting["reporting/ (portal_builder, review_diff, quality_report, metrics)"]
        Install["installation/ (init, update, uninstall)"]
    end
    Core --> Profile["Project Profile (harness.yaml + JSON Schema)"]
    Core --> TechAdapters["Technology Adapters (adapters/base.py, adapters/command.py)"]
    TechAdapters -. optional .-> UnityOpt["Optional Unity Adapter (adapters/unity/)"]
    Core -. optional .-> ExtOSS["External OSS (OpenSpec, Superpowers, MkDocs Material, gstack)"]
```

### Strict Dependency Rules
1. **Core never imports stack-specific modules**: `src/harness/{core,approval,guards,workflow,validation,reporting,installation}` has zero imports from `adapters/unity/` or any external engine/framework SDK.
2. **Project specifics live only in `harness.yaml`**: Languages, source/test roots, test/build commands, UI/DB/API flags, and protected path globs are declared per project.
3. **Personal settings never enter version control**: Local model overrides live in `.harness/models.local.yaml` (gitignored).

## 2. Inheritance Matrix from Reference Project

| Reference Component | Status in Reference | Disposition in `guarded-ai-dev-harness` |
|---|---|---|
| `approval_guard.py` | Implemented & verified | **Inherited & Generalized** -> `src/harness/approval/{manager,guard}.py` (extended to Python/JS/TS/Go/C#/Java/PHP/Rust, partial & additional approvals, hostname collection removed) |
| `deterministic_workflow.py` | Implemented & verified (Unity-coupled) | **Rebuilt Tech-Agnostic** -> `src/harness/workflow/engine.py` + `validation/quality_gate.py` (Unity removed from Core; supports both local hash-pinned and optional OpenSSH signed modes) |
| `workflow_gate.py` | Implemented & verified (SpecShip port) | **Inherited & Extended** -> `src/harness/workflow/phase_gate.py` (8 SpecShip phases + per-issue & total repair caps) |
| `integrity.py` | Implemented & verified (SpecShip port) | **Inherited & Generalized** -> `src/harness/guards/integrity.py` (profile-driven targets, fail-closed) |
| `spec_validator.py` | Implemented & verified | **Inherited & Generalized** -> `src/harness/validation/spec_validator.py` (UI screens optional for non-UI projects; multi-table boundary fix) |
| `traceability.py` | Implemented & verified (C#/NUnit only) | **Rebuilt Multi-Language** -> `src/harness/validation/traceability.py` (Python/JS/TS/Go/C# + JUnit/NUnit/JSON) |
| `deterministic_checks.py` | Implemented & verified (PNG + SQLite/OpenAPI + Unity capture) | **Split** -> `validation/contract_validator.py` + `validation/visual_validator.py` (Unity capture detached) |
| `context_router.py` | Implemented & verified (3 routes) | **Inherited & Extended** -> `src/harness/workflow/router.py` (5 routes: `FAST/STANDARD/STRICT/RECOVERY/REFACTOR`) |
| `sync_tools.py` | Implemented & verified | **Inherited & Generalized** -> `src/harness/adapters/agent_tools.py` + capability matrix |
| `portal_builder.py` | Implemented & verified (game-specific nav) | **Inherited & Generalized** -> `src/harness/reporting/portal_builder.py` (profile-adaptive nav) |
| `reverse_spec.py` | Implemented & verified (Unity C# only) | **Rebuilt Multi-Language** -> `src/harness/validation/reverse_spec.py` + legacy/target comparison |
| `review_diff.py` & `experiment_log.py` | Implemented & verified | **Inherited & Generalized** -> `src/harness/reporting/{review_diff,metrics}.py` |
| `unity_runner.py` & `unity_static.py` | Implemented & verified (Unity-specific) | **Isolated Optional Adapter** -> `src/harness/adapters/unity/` (game-specific identifiers stripped) |
| `Assets/`, `ProjectSettings/`, game specs/tests/PNGs | Project-specific | **Excluded (never copied)** |
| `unity-skills`, `unity-agent-plugin` | External (`LicenseRef-Unity-Companion-License`) | **Excluded (non-redistributable)** |
| Local Codex model slugs in `models.yaml` | Machine-specific | **Excluded** -> replaced with `tool_default` + `.harness/models.local.yaml` |
| Safety command/secret guard (`safety.py`) | Partially prose-only in reference | **Newly Implemented** -> `src/harness/guards/safety.py` |
| Installer (`init` / `update` / `uninstall`) | Not implemented in reference | **Newly Implemented** -> `src/harness/installation/installer.py` |

## 3. Writing a Custom Technology Adapter

Implement any protocol from `src/harness/adapters/base.py` (`TestRunner`, `BuildRunner`, `StaticAnalyzer`, `ApplicationLauncher`, `ScreenshotProvider`, `SchemaInspector`, `ContractValidator`, `AcceptanceDriver`, `CodeQualityAnalyzer`) and return an `AdapterResult`:

```python
from pathlib import Path
from harness.core.models import AdapterResult

class CustomTestRunner:
    def run_tests(self, repo_root: Path, output_dir: Path) -> AdapterResult:
        # Execute your runner with shell=False and parse structured results
        return AdapterResult(
            adapter_type="TestRunner",
            adapter_name="my-custom-runner",
            status="PASS",
            total_count=12,
            passed_count=12,
        )
```

For most teams, you do not need to write Python code at all—configuring `commands.*` in `harness.yaml` connects any language via `GenericCommandTestRunner` and `GenericCommandBuildRunner`.

## 4. Enforcement Capabilities vs. Limitations

| Control | Mechanism | Classification |
|---|---|---|
| Rejecting AI self-approval, tampered `approval.json`, out-of-scope protected diffs (file, granular `CHK-XXX`/`SPEC-XXX`/test method), `harness.yaml` guard disabling against base ref, skipped/same-count semantically weakened tests, gate relaxation, empty/missing test results, unrun/stale visual checks, DB `INSERT` mapping omissions, stale reports | Python CLI + Git diff + SHA-256 hashes + OpenSSH (`ssh-keygen -Y verify`) | **Mechanically detected & blocked when CLI / target CI runs** |
| Blocking path traversal, symlink escape, command injection, dangerous command patterns, secret log leakage in adapter commands | `paths.py` + `safety.py` + `shell=False` | **Mechanically prevented inside harness CLI execution** |
| Proving that `approval approve` was executed by a human rather than an AI passing a human name under the same OS user | `GUARDED_HARNESS_TRUST_DIR` OpenSSH signature (`ssh_signature_verified`) or target CI PR review (`--ci --pr-approved-by`) | **Requires isolated signing keys or protected branch CI + PR review (`unverified_local_claim` otherwise)** |
| Preventing a local AI agent with full shell access under the same OS user from running `--no-verify` or directly editing files outside the CLI | OS user boundary / sandboxing / GitHub branch protection + `.github/workflows/guarded-harness-gate.yml` + CODEOWNERS | **Not fully preventable by local repo files alone — enforce via sandbox + protected branch CI** |
| Following Progressive Disclosure, independent persona review in single-agent IDEs, and general semantic alignment (when `SpecSyncGuard` flags review candidates or tests change) | `AGENTS.md` + Skills + `phase-gate` verdict fields (`test_semantics_reviewed`, `spec_sync_decision`) + Human PR review | **Dependent on AI/independent reviewer compliance & human PR review** |
