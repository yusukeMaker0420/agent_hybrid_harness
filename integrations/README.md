# External OSS Integrations (`integrations/`)

`guarded-ai-dev-harness` integrates with established open-source engineering tools rather than reinventing their responsibilities. At the same time, **the harness's approval, quality, and safety guards always take precedence** when any upstream default conflicts with guarded development rules.

## Responsibility Matrix

| OSS | License | Dependency Type | Distribution Mode | Responsibility | Conflict Resolution / Priority Rule |
|---|---|---|---|---|---|
| **OpenSpec** (`@fission-ai/openspec` `2.3.0`) | MIT | Optional | External npm dependency | Official spec (`openspec/specs/`) and change proposal (`openspec/changes/`) convention & strict CLI validation | Harness `spec-check` and `approval check` enforce `path:line` evidence, `CHK-XXX` consistency, and human batch approval before modifying specs. |
| **Superpowers** (`obra/superpowers` `7.0.2`) | MIT | Optional | External companion skills (not re-bundled) | Brainstorming, planning, TDD, systematic debugging, parallel agent workflows | Plan outputs are consolidated under `openspec/changes/<id>/` (no duplicate plan folders). Batch approval is required before touching protected tests/specs. |
| **AWS Reverse Spec Flow** (`2.2.1`) | MIT-0 | Required (ported) | Ported Python logic (`reverse_spec.py`, `spec_validator.py`) | Denominator code graph, `path:line` evidence citations, `UNKNOWN` tracking, legacy/target comparison | Extracted facts are marked `observed_from_code` and never promoted to `approved` without human approval. |
| **AWS SpecShip** (`3c75e79f5d5b`) | MIT | Required (ported) | Ported Python logic (`phase_gate.py`, `integrity.py`) | Phase progression (`RECON/PLAN/APPROVAL/BUILD/VALIDATE/RECOVER/SHIP/RESUME`), independent review, repair caps, SHA-256 manifest | **Critical Override**: SpecShip's autonomous mode MUST NOT bypass batch approval for specs/tests/screenshots or override a failed mechanical quality gate. |
| **gstack** (`garrytan/gstack`) | MIT | Optional | **Not installed / not bundled** (guide only) | Optional companion review/security/QA skills | Install externally with a pinned commit if desired. Never reported as installed unless present locally; harness guards remain authoritative. |
| **MkDocs Material** (`9.8.2`) + **Mermaid** | MIT | Optional (`[docs]` / `[full]`) | External Python dependency + portal runtime | Human-readable specification portal with Japanese/English search and diagrams | Generated `artifacts/portal-src/` and `site/` are derived outputs only and never edited manually. |

## Excluded Reference-Project Components

During generalization from the reference Unity project, the following components were **explicitly excluded**:
- `Unity Official Agent Skills` & `Unity Official Agent Plugin` (`LicenseRef-Unity-Companion-License`) — excluded due to proprietary companion license terms and engine-specific scope.
- Any game source code, Unity assets, game-specific specs/tests, and local personal model cache identifiers.

## Protecting Custom Safety Rules Across OSS Updates

- Upstream tools are never allowed to overwrite `.harness/rules/`, `harness.yaml`, `.githooks/`, or `src/harness/`.
- `guarded-harness update` inspects file hashes before applying changes, preserves `harness.yaml` and `.harness/models.local.yaml`, and halts unless `--approve-guard-update` is explicitly supplied when guard files change.
