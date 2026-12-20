"""品質・検収統合レポート生成モジュール。

@file src/harness/reporting/quality_report.py
@description 仕様検証、トレーサビリティ、データ契約、整合性マニフェスト、最新品質ゲート結果を
    JSON および人間向け Markdown（`artifacts/reports/quality-report.{json,md}`）へ出力する。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.core.config import load_project_profile
from harness.core.paths import normalize_rel_path
from harness.guards.integrity import verify_integrity_manifest
from harness.validation.quality_gate import latest_report_path, verify_report_freshness
from harness.validation.spec_validator import check_specs
from harness.validation.traceability import compute_traceability


def generate_quality_report(repo_root: Path) -> tuple[Path, Path, dict[str, Any]]:
    """現在の品質状況を集計し JSON と Markdown レポートを生成する。"""
    profile = load_project_profile(repo_root)
    spec_rep, _ = check_specs(repo_root)
    trace_rep = compute_traceability(repo_root)
    integ_res = verify_integrity_manifest(repo_root)

    artifacts_root = repo_root / normalize_rel_path(profile.paths.artifacts_dir)
    latest_val_ptr = artifacts_root / "validations" / "latest.json"
    latest_validation: dict[str, Any] | None = None
    if latest_val_ptr.is_file():
        try:
            rep_file = latest_report_path(repo_root, artifacts_root)
            errors = verify_report_freshness(repo_root, rep_file, max_age_hours=profile.gates.evidence_max_age_hours)
            data = json.loads(rep_file.read_bytes())
            if not isinstance(data, dict):
                raise ValueError("品質ゲートの形式が不正です。")
            latest_validation = data
            if errors:
                latest_validation.update(ok=False, validation_errors=errors)
        except (OSError, ValueError) as exc:
            latest_validation = {"ok": False, "validation_errors": [str(exc)]}

    payload: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "project": profile.project.model_dump(),
        "integrity": {
            "ok": integ_res.ok,
            "verified_files": integ_res.verified_count,
            "errors": integ_res.errors,
        },
        "spec_check": spec_rep.model_dump(),
        "traceability": trace_rep.to_dict(),
        "latest_validation": latest_validation,
    }

    reports_dir = artifacts_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / "quality-report.json"
    md_path = reports_dir / "quality-report.md"

    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    md_lines = [
        f"# {profile.project.name} 品質・検収レポート",
        "",
        f"- 生成日時: `{payload['generated_at']}`",
        f"- プロジェクト種別: `{profile.project.type}` / 言語: `{', '.join(profile.project.languages)}`",
        f"- 整合性マニフェスト: `{'PASS' if integ_res.ok else 'FAIL/UNINITIALIZED'}` ({integ_res.verified_count} files)",
        f"- 仕様検証: `{'PASS' if spec_rep.passed else 'FAIL'}` (valid={spec_rep.valid_specs}/{spec_rep.checked_files}, unknowns={spec_rep.unknown_count})",
        f"- トレーサビリティ: 検出テスト `{len(trace_rep.discovered_tests)}` 件 / 未検証仕様 `{trace_rep.unverified_count}` 件 / 監査指摘 `{len(trace_rep.test_audit_issues)}` 件",
    ]
    if latest_validation:
        md_lines.extend(
            [
                f"- 最新品質ゲート (`{latest_validation.get('run_id')}`): `{'PASS' if latest_validation.get('ok') else 'FAIL'}`",
                "",
                "## 最新品質ゲート詳細",
                "",
                "| ガード | 対象 | 状態 | 詳細 |",
                "|---|---|---|---|",
            ]
        )
        for error in latest_validation.get("validation_errors", []):
            md_lines.append(f"| 結果検証 | 最新レポート | FAIL | {error} |")
        for g in latest_validation.get("gates") or []:
            if not isinstance(g, dict):
                continue
            md_lines.append(f"| {g.get('guard')} | {g.get('target')} | `{g.get('status')}` | {g.get('violation') or g.get('detail') or '-'} |")
    md_lines.append("")

    md_path.write_text("\n".join(md_lines), encoding="utf-8", newline="\n")
    return json_path, md_path, payload
