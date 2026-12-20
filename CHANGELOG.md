# Changelog

All notable changes to `guarded-ai-dev-harness` will be documented in this file.

## [0.2.0] - Unreleased

- Reimplemented phase checks, repair budgets, integrity inventories, recovery and citations.
- Made the bundled development skills self-contained. Workflow steps use phase.
- Kept the old project flags readable. They no longer select companion skills.
- Made remote diagram rendering opt-in and disabled remote theme fonts.
- Added compatibility tests and a dependency review inventory.

## [0.1.0] - Public Release Candidate

### Added
- Technology-agnostic Core (`src/harness/core/`, `approval/`, `guards/`, `workflow/`, `validation/`, `reporting/`, `installation/`, `cli/`).
- Batch approval workflow (`approval snapshot`, `approve`, `approve-add`, `check`) with proposal/scope/digest SHA-256 pinning, partial approval, additional approval revisions, AI self-approval rejection, and multi-language test weakening detection (Python, JS/TS, Go, C#, Java, PHP, Rust).
- Five-route development router (`FAST`, `STANDARD`, `STRICT`, `RECOVERY`, `REFACTOR`) with Progressive Disclosure context selection.
- AWS SpecShip phase-gate integration (`RECON`, `PLAN`, `APPROVAL`, `BUILD`, `VALIDATE`, `RECOVER`, `SHIP`, `RESUME`) with per-issue and total repair caps and fail-closed SHA-256 integrity manifest.
- AWS Reverse Spec Flow multi-language code-graph generator, next-ID allocator, and independent legacy/target comparison helper.
- Spec validator (`CHK-XXX`, `DATA-XXX`, `API-XXX`, `EXT-XXX`, Mermaid flowchart, decision table, OpenAPI endpoint match, `path:line` evidence, relative links, sample contamination).
- Data contract validator (OpenAPI / JSON Schema / SQLite field mapping + destructive SQL migration detection) and visual PNG RGBA diff validator (auto `NOT_APPLICABLE` when `has_ui: false`).
- Project profile schema (`schemas/project-profile.schema.json`), automatic tech-stack detector (`detect`), and centralized model config (`profiles/models.default.yaml`) with local override support.
- AI tool adapters for Antigravity, Codex, and Cursor (`sync` / `sync --check`) and optional isolated Unity adapter (`src/harness/adapters/unity/`).
- Safe idempotent `init`, `update` (with rollback and guard-update approval check), and `uninstall` commands.
- Two independent synthetic sample projects: `examples/cli-calculator-py/` (Python CLI) and `examples/task-api-web-node/` (Node.js Web + REST API + SQLite).
- GitHub Actions CI workflow (`.github/workflows/ci.yml`) and comprehensive unit/integration/security test suite.
