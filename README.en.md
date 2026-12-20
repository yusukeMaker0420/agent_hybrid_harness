# guarded-ai-dev-harness

[日本語版 README](README.md) | [Architecture & Inheritance](docs/architecture.md) | [External OSS Integrations](integrations/README.md) | [Security Policy](SECURITY.md)

**Prior written permission is required for use.** See [LICENSE](LICENSE) and the [dependency review](integrations/README.md).
All 16 bundled skills work without companion skill packages. Workflow checks, integrity and recovery run locally. The OpenSpec CLI is optional. Portal diagrams show source by default. Set `external_oss.mermaid_cdn` to true to enable remote rendering via unpkg.

**A technology-agnostic, guarded autonomous AI development harness** that lets engineers—including less experienced developers—delegate implementation autonomously to AI coding agents while mechanically preventing unapproved specification changes, weakened tests, regressions, and incomplete acceptance.

> **Core Principle:** AI handles implementation judgment; deterministic programs enforce guardrails and collect evidence; humans retain authority over specifications and acceptance criteria.

---

## Quick Start (3 Minutes)

```bash
# 1. Install (Python 3.11+ required; [full] includes MkDocs Material & Pillow)
pip install -e ".[full]"

# 2. Inspect an existing project (non-destructive)
guarded-harness detect --path /path/to/your-project

# 3. Preview installation changes (dry run, writes nothing)
guarded-harness init --path /path/to/your-project --dry-run

# 4. Install into your project (backs up conflicts, idempotent)
guarded-harness init --path /path/to/your-project

# 5. Run mechanical quality gates
guarded-harness validate --strict --path /path/to/your-project
```

Once installed, developers simply describe tasks in natural language to their AI coding tool (Antigravity, Codex, or Cursor). The agent reads `AGENTS.md`, calls `guarded-harness route`, presents a **single batch approval request** when protected specs/tests/screenshots need changes, and then develops autonomously within the approved scope.

---

## Why This Exists (vs. Ad-Hoc Vibe Coding)

| Aspect | Typical Vibe Coding | `guarded-ai-dev-harness` |
|---|---|---|
| Spec & test integrity | AI quietly edits specs or weakens assertions to make tests pass | Protected paths require human **batch approval** with SHA-256 scope pinning; `approval check` blocks unapproved diffs, skips, and weakened assertions |
| Completion judgment | AI says "all done!" | Non-zero exit code from `validate --strict` if tests were not run, 0 tests ran, results are missing/stale, or specs are broken |
| Context / token usage | Huge monolithic prompt files loaded every turn | Compact `AGENTS.md` + `route` Progressive Disclosure loads only relevant rules, skills, and templates |
| Approval friction | Either zero guardrails or annoying micro-confirmations | One consolidated upfront batch approval -> autonomous execution inside approved scope -> re-approval only if scope expands |
| Non-engineer visibility | Code diffs only | Check specs with Mermaid flowcharts & decision tables, 4-part `review-diff`, and MkDocs Material spec portal |

---

## Key Capabilities

- **Technology-Agnostic Core**: Zero direct dependency on Unity, React, Laravel, Go, or any specific framework. Stack specifics live in `harness.yaml` and adapters.
- **Five-Route Development Router (`route`)**: Automatically classifies natural-language requests into `FAST`, `STANDARD`, `STRICT`, `RECOVERY`, or `REFACTOR` without skipping safety or approval invariants.
- **Consolidated Batch Approval & Mechanical Guards (`approval`)**:
  - Covers official specs, screen specs, DB/API contracts, tests, test fixtures, official screenshots, quality gates, and guard files.
  - Supports full approval, partial approval (`--partial-path`), additional approval (`approve-add`), and rejects AI/subagent identifiers (`ai`, `agent`, etc.) and post-approval `approval.json` tampering.
  - Distinguishes **content/scope SHA-256 integrity** from **human approval authenticity** (`unverified_local_claim` vs. `ssh_signature_verified` via `GUARDED_HARNESS_TRUST_DIR` vs. `trusted_ci_verified` via CI `--pr-approved-by`), and detects `harness.yaml` guard disabling (`approval_guard.enabled: false`) or `protected_paths` shrinkage against the base ref.
  - Enforces granular scope inside approved spec files (`target_check_ids`, `preserved_specs`, `target_sections`, multi-`SPEC-XXX` sections) and test files (detecting unapproved method modifications/deletions), plus multi-language test degradation (`skip`/`Ignore`, weak assertions, commented-out assertions, same-count strict-to-weak expectation replacements, assertion drops, and gate relaxation).
- **DB/API Contract, Spec Sync & Visual Verification**:
  - Validates OpenAPI / JSON Schema <-> SQLite field mappings, blocks destructive SQL migrations, and detects missing mapped columns in DB `INSERT` statements, undeclared `CHK-XXX`/API routes, and HTML-to-screen-spec drift (`SpecSyncGuard`), while flagging behavioral diffs for independent reviewer confirmation.
  - Executes `commands.screenshot_capture`, compares official vs. candidate PNG screenshots with RGBA pixel diffs, binds results to UI/source fingerprints, rejects unexecuted/stale/unpromoted screen changes (`NOT_RUN` / `FAIL`), and supports acceptance-gated promotion (`visual verify` / `visual promote`). Automatically `NOT_APPLICABLE` when `project.has_ui: false`.
- **Target-Project CI Installer**:
  - `guarded-harness init` installs a dedicated target-project quality gate workflow (`.github/workflows/guarded-harness-gate.yml`) separate from this harness repository's own `.github/workflows/ci.yml`.
- **Safe Install, Update, and Uninstall**: Dry-run, automatic backups, idempotent re-install, protected project/local config updates with rollback, and clean removal preserving project code, specs, and tests.

---

## Supported AI Tools & Verified Scope

### AI Coding Agents

| Tool | Instructions | Skills Sync | Subagents | Hooks / Local Enforcement | Model Selection |
|---|---|---|---|---|---|
| **Google Antigravity** | `AGENTS.md` / `.agents/rules/` (native) | `.agents/skills/` (native) | Supported (`invoke_subagent`) | Partial (workspace/plugin dependent) | Tier enum (`pro`/`inherit`/`flash`/`flash_lite`) or tool default |
| **OpenAI Codex** | `AGENTS.md` (native) | `.agents/skills/` (native) | Tool-version dependent (fallback: fresh review session) | Not guaranteed by repo files alone (use Git hook + CI) | Tool default (local override via `.harness/models.local.yaml`) |
| **Cursor** | `.cursor/rules/00-guarded-harness.mdc` + `10-*.mdc` (generated) | `.cursor/skills/` (synced by `sync`) | IDE-version dependent (fallback: separate reviewer chat) | Not enforced by rules alone (use Git hook + CI) | IDE-managed |

### Actually Verified Environments & Stacks

- **OS Verified**: Windows 11 / PowerShell 5.1 + Python 3.12.1 + Node.js v24.11.1 + Git 2.51.
- **OS Untested Locally**: macOS, Linux, WSL (POSIX wrappers `installers/harness.sh` and `.github/workflows/ci.yml` on `ubuntu-latest` are included, but only Windows was executed locally in this workspace).
- **Verified Sample Stacks**:
  1. `examples/cli-calculator-py/` — Python 3.12 CLI / Library (no UI, no DB; pytest + JUnit XML + MkDocs portal).
  2. `examples/task-api-web-node/` — Node.js 24 Web UI + REST API + SQLite (OpenAPI <-> SQLite contract validation + PNG visual diff + screen spec auto-aggregation + MkDocs portal).
- **Optional Adapters**: `src/harness/adapters/unity/` is extracted without game-specific code as an isolated optional adapter (not executed against a live Unity Editor in this repo).

---

## Capability Enforcement Status (Honest Classification)

| Capability | Status | Enforcement Boundary & Notes |
|---|---|---|
| Unapproved protected diffs, scope violations (file, `SPEC-XXX`/`CHK-XXX`, test method), test skips/weakening, gate/guard disabling against base ref | **Implemented (Mechanically Enforced)** | Enforced by `approval check` / `validate --strict` when executed via CLI or target CI. |
| Content-hash integrity vs. human approval authenticity (`unverified_local_claim` vs. OpenSSH / CI PR) | **Implemented (with Boundary)** | Local SHA-256 proves proposal/scope integrity only; human identity requires `GUARDED_HARNESS_TRUST_DIR` OpenSSH signature or trusted CI + PR review (`--ci --require-authentic-approval`). |
| Screenshot capture, RGBA pixel diff, UI source fingerprint freshness, promotion | **Implemented (Mechanically Enforced)** | Requires `commands.screenshot_capture` (or fresh `visual-report.json`); unexecuted UI checks fail with `NOT_RUN`, never `PASS`. |
| DB `INSERT` persistence column omission, undeclared `CHK-XXX`/API, screen element/constraint drift | **Implemented (Mechanically Enforced)** | Enforced by `SpecSyncGuard` + `DataContractGuard` against `data-mapping.yaml`, OpenAPI, and `scr-*.md`. |
| General implementation logic vs. prose spec alignment (arbitrary conditional branches) | **AI-Dependent (Assisted by Guard)** | `SpecSyncGuard` flags behavioral diff candidates in `spec-sync.json` / `review-diff.md`; `phase-gate` requires independent reviewer `spec_sync_decision` and `test_semantics_reviewed`. |
| Preventing a local AI agent under the same OS user from running `--no-verify`, bypassing CLI, or typing arbitrary human names | **Partial / OS Boundary** | Cannot be prevented by local repo files alone; enforced by protected branches + `.github/workflows/guarded-harness-gate.yml` + CODEOWNERS + human PR review (or OpenSSH keys outside agent write access). |
| macOS, Linux, WSL, live Unity Editor execution | **Untested Locally** | Only Windows 11 local execution was run in this repo; POSIX wrapper (`installers/harness.sh`) and target CI template (`installers/project-ci.yml`) are bundled (harness CI checks `init` creation of `guarded-harness-gate.yml`, without executing `project-ci.yml` end-to-end). |

---

## Architecture Overview

```mermaid
flowchart LR
    Request["Natural Language Request"] --> Router["5-Route Router (FAST/STANDARD/STRICT/RECOVERY/REFACTOR)"]
    Router --> Investigate["Read-Only Investigation & Plan"]
    Investigate --> BatchApproval["Human Batch Approval (approval.json + SHA-256)"]
    BatchApproval --> AutonDev["Autonomous TDD & Implementation (within approved scope)"]
    AutonDev --> Gates["Mechanical Quality Gates (validate --strict)"]
    Gates --> Review["Independent Review & AI Acceptance"]
    Review --> Ship["Auto-Update Docs, Portal & Review Diff"]
```

See [docs/architecture.md](docs/architecture.md) for the full module dependency diagram and custom adapter guide.

---

## Common Workflows

### 1. Everyday Feature Development / Bug Fix
Ask your AI agent naturally (e.g., *"Add a 10% discount rule to pricing calculation"*). The agent runs `guarded-harness route`, investigates specs/tests, presents a single batch approval request, records approval, and autonomously runs TDD -> implementation -> independent review -> AI acceptance -> `validate --strict` -> docs & portal update.

### 2. Legacy Specification Recovery (`RECOVERY`)
```bash
guarded-harness code-graph --next-id
guarded-harness route --prompt "既存システムの仕様復元と移植漏れ調査"
```
Extracts `observed_from_code` specs with `path:line` citations and marks uncertain items `UNKNOWN` without promoting them to `approved` automatically.

### 3. Safe Refactoring (`REFACTOR`)
```bash
guarded-harness route --prompt "振る舞いを維持したリファクタリング"
```
Measures code quality baseline -> locks behavior with approved Characterization Tests -> refactors incrementally while keeping tests GREEN -> compares behavior & metrics.

### 4. Specification Portal
```bash
guarded-harness docs-build --strict
guarded-harness docs-serve --dev-addr 127.0.0.1:8000
```

### 5. Model Configuration (No Hardcoded Unverified IDs)
Shared defaults live in `profiles/models.default.yaml` (using `tool_default` so it works out of the box). To assign personal models locally without committing them, copy `profiles/models.local.example.yaml` to `.harness/models.local.yaml` (gitignored).

### 6. Project Profile (`harness.yaml`)
Validated against `schemas/project-profile.schema.json`. Declare `commands.test`, `commands.test_results_format`, `project.has_ui`, `project.has_database`, `project.has_api`, and `protected_paths`.

All specification-related files default under `docs/` (`docs/specs/`, `docs/changes/`, `docs/screens/`, `docs/contracts/`, and `docs/overview/`). Projects using the optional OpenSpec CLI or keeping an existing layout can explicitly set `paths.*` in `harness.yaml` (e.g., `openspec/specs`, `openspec/changes`).

### 7. Update & Uninstall
```bash
# Preview and apply updates (preserves harness.yaml, models.local.yaml, specs, tests)
guarded-harness update --dry-run
guarded-harness update --approve-guard-update

# Cleanly remove harness files only (never deletes project code, specs, or tests)
guarded-harness uninstall --dry-run
guarded-harness uninstall
```

---

## CLI Reference (Implemented Commands)

| Command | Purpose |
|---|---|
| `guarded-harness detect` | Non-destructively detect stack and suggest `harness.yaml` |
| `guarded-harness init [--dry-run]` | Install harness safely with backup & idempotency |
| `guarded-harness doctor` | Diagnose Python, Git, profile, and optional tools (OpenSpec, MkDocs, Pillow) |
| `guarded-harness setup` | Validate configs, sync AI tools, generate SHA-256 manifest & code graph |
| `guarded-harness sync [--check]` | Sync `.agents/skills/` to Cursor & index, or check drift |
| `guarded-harness update [--dry-run] [--approve-guard-update]` | Safely update harness assets with rollback protection |
| `guarded-harness uninstall [--dry-run]` | Remove harness-managed files while preserving project & specs |
| `guarded-harness route --prompt "..."` | Select route and minimal Progressive Disclosure files |
| `guarded-harness status [--change-id ...]` | Show project, approval guard, model mapping, and workflow status |
| `guarded-harness approval attribution\|snapshot\|approve\|approve-add\|check` | Manage batch/partial/additional approvals and check protected diffs (`guard` alias supported; supports `--base`, `--head`, `--ci`, `--require-authentic-approval`, `--pr-approved-by`) |
| `guarded-harness visual verify\|promote` | Capture/compare UI screenshots against UI source fingerprints and promote accepted candidates to official baselines |
| `guarded-harness validate --strict` | Run all mechanical quality gates including `SpecSyncGuard` and `ScreenshotGuard` (supports `--base`, `--head`, `--ci`) |
| `guarded-harness test` | Run configured test command with strict result parsing |
| `guarded-harness spec-check` | Verify spec frontmatter, `path:line` evidence, IDs, tables, Mermaid, OpenAPI, links |
| `guarded-harness trace [--strict]` | Audit tests and trace `SPEC-XXX` / `CHK-XXX` to executed results |
| `guarded-harness code-graph [--next-id]` | Generate multi-language code graph & next spec ID |
| `guarded-harness docs-build` / `docs-serve` | Deterministically build / locally serve MkDocs Material spec portal |
| `guarded-harness report` / `review-diff` | Generate quality/acceptance report and 4-part review diff |
| `guarded-harness resume --change-id ...` | Re-validate base commit, diffs, approval, and freshness before resuming |
| `guarded-harness phase-gate --phase ... --change-id ...` | Verify phase evidence, approvals and independent review |
| `guarded-harness workflow start\|validate\|finish` | Manage workflow baseline, validation, and completion |

*(Note: AI reasoning steps such as writing specs, authoring code, or performing exploratory QA are executed by the AI coding agent—not by the CLI alone.)*

---

## Security & Honest Limitations

- Local CLI checks and `.githooks/pre-commit` run under the same OS user privileges as a local AI agent and therefore **cannot prevent a determined local shell process from bypassing local files**.
- Treat **protected Git branches + target-project CI (`.github/workflows/guarded-harness-gate.yml`, separate from this harness repo's `.github/workflows/ci.yml`) + CODEOWNERS + independent human PR approval** (and optional OpenSSH attestations via `GUARDED_HARNESS_TRUST_DIR`) as the authoritative trust boundary.
- Local unkeyed SHA-256 hashes in `approval.json` verify content/scope integrity (`unverified_local_claim`)—they do **not** cryptographically prove that a human (rather than a local AI passing a human name) ran `approval approve`. Use OpenSSH signing or CI PR approval for authenticity.
- See [SECURITY.md](SECURITY.md) for the full threat model and boundaries.

## Troubleshooting

- **`MISSING_GIT_USER_NAME`**: Configure `git config user.name "<Your Name>"`. The harness refuses to guess or substitute placeholders.
- **`TestExecutionGuard: NOT_RUN`**: Configure `commands.test` in `harness.yaml`. Strict validation never treats unexecuted or 0-test runs as PASS.
- **`mkdocs` or `Pillow` missing**: Install optional extras via `pip install -e ".[full]"`.
- **Windows `pre-commit` hook**: Enable locally via `git config core.hooksPath .githooks`.

## License

**All Rights Reserved.** The original project material requires prior written permission from the copyright holders for use, modification, or redistribution, subject to applicable law and the hosting platform's terms. See [LICENSE](LICENSE) and [NOTICE](NOTICE) for the applicable terms and third-party licenses.
