"""実測メトリクス・運用評価ログ記録モジュール。

@file src/harness/reporting/metrics.py
@description インストール時間、初期化時間、品質ゲート実行時間、テスト時間、承認要求回数、
    修復試行回数、トークン消費量（取得不能時は推定せず unavailable）を記録・集計する。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from harness.core.config import load_project_profile
from harness.core.models import ExperimentRunRecord, TokenUsageRecord, WorkflowRoute
from harness.core.paths import normalize_rel_path


def _metrics_dir(repo_root: Path) -> Path:
    profile = load_project_profile(repo_root)
    path = repo_root / normalize_rel_path(profile.paths.artifacts_dir) / "metrics"
    path.mkdir(parents=True, exist_ok=True)
    return path


def start_metric_run(
    repo_root: Path,
    *,
    mode: Literal["no_skills", "sdd_only", "tdd_only", "full_harness"] = "full_harness",
    workflow: WorkflowRoute = "standard",
    task_summary: str,
    models_used: list[str] | None = None,
    skills_used: list[str] | None = None,
) -> tuple[ExperimentRunRecord, Path]:
    """運用計測セッションを開始する。"""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_id = f"{stamp}-{mode}-{uuid.uuid4().hex[:6]}"
    record = ExperimentRunRecord(
        run_id=run_id,
        experiment_mode=mode,
        task_summary=task_summary,
        workflow=workflow,
        models_used=models_used or [],
        skills_used=skills_used or [],
        token_usage=TokenUsageRecord(status="unavailable"),
    )
    out_file = _metrics_dir(repo_root) / f"{run_id}.json"
    out_file.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return record, out_file


def finish_metric_run(
    repo_root: Path,
    run_id: str,
    *,
    human_confirmations: int = 0,
    unnecessary_stops: int = 0,
    review_findings_count: int = 0,
    repair_attempts: int = 0,
    spec_changes_count: int = 0,
    timings_seconds: dict[str, float] | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> tuple[ExperimentRunRecord, Path]:
    """計測セッションを完了更新する。トークン数は実測値がない限り unavailable を維持する。"""
    out_file = _metrics_dir(repo_root) / f"{run_id}.json"
    if not out_file.is_file():
        raise FileNotFoundError(f"計測レコードが見つかりません: {out_file}")

    record = ExperimentRunRecord.model_validate(json.loads(out_file.read_text(encoding="utf-8")))
    record.finished_at = datetime.now(UTC).isoformat()
    record.human_confirmations = human_confirmations
    record.unnecessary_stops = unnecessary_stops
    record.review_findings_count = review_findings_count
    record.repair_attempts = repair_attempts
    record.spec_changes_count = spec_changes_count
    if timings_seconds:
        record.timings_seconds.update(timings_seconds)

    if input_tokens is not None and output_tokens is not None:
        record.token_usage = TokenUsageRecord(
            status="recorded",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
            note="実測値記録",
        )
    else:
        record.token_usage = TokenUsageRecord(
            status="unavailable",
            note="取得不可のため未記録（推定値なし）",
        )

    out_file.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return record, out_file


def list_metric_runs(repo_root: Path) -> list[ExperimentRunRecord]:
    """保存済み計測レコードを全件読み込む。"""
    mdir = _metrics_dir(repo_root)
    return [
        ExperimentRunRecord.model_validate(json.loads(p.read_text(encoding="utf-8")))
        for p in sorted(mdir.glob("*.json"))
    ]
