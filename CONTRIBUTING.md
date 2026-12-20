# Contributing to `guarded-ai-dev-harness`

Thank you for your interest in contributing to `guarded-ai-dev-harness`.

## Development Setup

```bash
python -m venv .venv
# Windows PowerShell
.\.venv\Scripts\python.exe -m pip install -e ".[full,dev]"
# macOS / Linux / WSL
.venv/bin/python -m pip install -e ".[full,dev]"
```

## Verification Before Submitting a PR

Run all quality checks locally:

```bash
ruff check src tests
mypy src
pytest -v
```

## Design Rules

1. **Keep Core Technology-Agnostic**: Modules under `src/harness/` (excluding `src/harness/adapters/unity/`) must not import or hardcode Unity, React, Laravel, Go, or other stack-specific dependencies.
2. **Never Weaken Safety or Approval Defaults**: Changes to approval guards, test quality audits, or safety checks must include negative regression tests proving the bypass is blocked.
3. **No Personal Info or Secrets**: Never commit local absolute paths, usernames, email addresses, API keys, or proprietary project assets.
4. **License Compliance**: Record external integrations in `integrations/external-sources.yaml`. Update NOTICE when attribution applies, preserve historical notices, and regenerate the dependency inventory when Python dependencies change. Keep the bundled skills usable without external skill packages.
