# Security Policy (`SECURITY.md`)

## 1. Security Model & Honest Trust Boundaries

`guarded-ai-dev-harness` enforces mechanical checks in code rather than relying solely on AI prompts. However, **local file-based guards running under the same OS user account as an AI coding agent cannot provide cryptographic tamper-proofing on their own**.

Understanding the distinction between **mechanically prevented**, **post-hoc detected**, and **agent-compliance dependent** controls is essential:

| Layer | What It Can Do | Known Limitations |
|---|---|---|
| Local CLI (`approval check`, `validate --strict`, `safety.py`) | Mechanically blocks command injection, dangerous command patterns, path traversal, symlink escape, secret log leakage, unapproved protected diffs (including granular spec/test scope and `harness.yaml` guard disabling against base ref), test weakening, DB `INSERT` mapping omissions, unrun/stale visual checks, and stale validation results when executed. | An AI agent running with full shell access under the same OS user can bypass local hooks (`--no-verify`), edit local files, or pass an arbitrary human name to `approval approve` (`unverified_local_claim`). Local SHA-256 hashes prove content integrity, **not** human identity. |
| Local Git Hooks (`.githooks/pre-commit`) | Automatically checks sync drift and approval scope before commit (both working tree and staged index). | Can be bypassed with `--no-verify` by a local process with the same OS privileges. |
| Trusted Target-Project CI (`.github/workflows/guarded-harness-gate.yml`) + Protected Branches + CODEOWNERS + Human PR Review | **Final authoritative trust boundary.** Verifies diffs against the trusted base branch (`--base ... --head HEAD --ci`), blocks guard/profile tampering, and enforces independent human PR review (distinct from the harness repository's own `.github/workflows/ci.yml`). | Requires repository administrators to enable branch protection, required status checks, and PR approvals on GitHub/GitLab. |
| Optional OpenSSH Attestation (`GUARDED_HARNESS_TRUST_DIR`) | Verifies signed approval (`approval.allowed_signers` + `approval.json.sig`) and signed review/acceptance statements using `ssh-keygen -Y verify`. | Requires private keys and `allowed_signers` to be stored outside agent-writable directories. |

## 2. Outbound Network & Data Transmission

- `guarded-ai-dev-harness` itself **never** transmits source code, specifications, tests, or logs to any proprietary external telemetry server.
- When calling optional OpenSpec CLI, `OPENSPEC_TELEMETRY=0` is explicitly set.
- Generated portals display diagram source locally by default. Setting `external_oss.mermaid_cdn` to true loads third-party JavaScript from unpkg in the browser. Keep this disabled for private portals unless the script and its origin have been approved.
- **AI Model Providers**: What data is transmitted to AI model vendors (Google, OpenAI, Anthropic, etc.) is governed solely by the configuration, privacy controls, and contract of the AI coding tool you use (Antigravity, Codex, Cursor, etc.).

## 3. Prohibited Operations

By design and policy, the harness prohibits autonomous execution of:
- Production environment or production database access/mutations
- Cloud resource or IAM / authentication mutations
- Destructive Git operations (`git push --force`, `git reset --hard`, `git clean -fd`) and unapproved `git push` / deploy
- Piping remote scripts directly to a shell (`curl ... | sh`, `irm ... | iex`)
- Editing or deleting files outside the workspace repository
- OS desktop mouse/keyboard/focus takeover during testing or acceptance

## 4. Reporting Vulnerabilities

If you discover a security flaw in `guarded-ai-dev-harness` (such as a guard bypass, path traversal, or command injection vector), please report it privately to the repository maintainers before disclosing it publicly. Do not include live credentials or customer data in bug reports.
