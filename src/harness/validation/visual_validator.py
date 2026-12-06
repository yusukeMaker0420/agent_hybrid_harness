"""正式画像・撮影候補画像・差分画像の比較検証および昇格管理モジュール。

@file src/harness/validation/visual_validator.py
@description PNG 画像の RGBA ピクセル比較・差分ハイライト画像生成・自動撮影コマンド実行・
    UI/画面仕様ソース指紋との鮮度紐付け・承認済み画面変更の正式画像昇格（promote）を提供する。
    画面を持たないプロジェクト（`project.has_ui: false`）では自動的に適用対象外とする。

Why:
    `has_ui: true` のプロジェクトで画像比較を未実行のまま PASS にする抜け穴を塞ぎ、
    古い撮影候補や検証結果の再利用・無承認の画面差分・承認済み画像更新漏れを機械的に防ぐため。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from harness.adapters.command import run_safe_command
from harness.approval.guard import _find_matching_approval_record, verify_approval_record_integrity
from harness.approval.manager import approval_file_path, is_forbidden_approver
from harness.core.config import load_project_profile
from harness.core.git_ops import collect_changed_entries, get_head_commit, is_git_repo
from harness.core.models import ApprovalRecord, GateStatus
from harness.core.paths import ensure_within_repo, matches_any_glob, normalize_rel_path, sha256_file

VisualStatus = Literal["PASS", "FAIL", "BLOCKED", "NOT_APPLICABLE"]
MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
UI_FILE_EXTS = {".html", ".htm", ".css", ".scss", ".js", ".mjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte"}
IGNORED_PARTS = {".git", ".venv", "node_modules", ".pytest_cache", "__pycache__", "dist", "build", "site"}


@dataclass
class VisualComparisonResult:
    """スクリーンショット1ケースの比較結果。"""

    case_id: str
    status: VisualStatus
    message: str
    baseline_path: str
    candidate_path: str | None = None
    diff_path: str | None = None
    changed_pixels: int = 0
    total_pixels: int = 0


@dataclass
class VisualSuiteResult:
    """UI プロジェクト全体のスクリーンショット検証結果。"""

    status: GateStatus
    message: str
    report_path: Path | None = None
    cases: list[VisualComparisonResult] = field(default_factory=list)
    evidence_paths: list[Path] = field(default_factory=list)
    ui_source_fingerprint: str = ""


# === 単体画像比較 ===


def compare_png_images(
    baseline: Path,
    candidate: Path,
    diff_out: Path,
    *,
    expected_size: tuple[int, int] | None = None,
    max_diff_ratio: float = 0.0,
) -> VisualComparisonResult:
    """正式画像（baseline）と撮影候補画像（candidate）を RGBA 単位で比較し差分画像を生成する。"""
    try:
        from PIL import Image, ImageChops
    except ImportError:
        return VisualComparisonResult(
            case_id=baseline.stem,
            status="BLOCKED",
            message="Pillow が未インストールのため画像比較を実行できません（`pip install 'guarded-ai-dev-harness[visual]'`）。",
            baseline_path=str(baseline),
            candidate_path=str(candidate),
        )

    if not baseline.is_file() or not candidate.is_file():
        return VisualComparisonResult(
            case_id=baseline.stem,
            status="BLOCKED",
            message="正式画像または撮影候補画像が見つかりません。",
            baseline_path=str(baseline),
            candidate_path=str(candidate),
        )

    try:
        with Image.open(baseline) as ref_img, Image.open(candidate) as cand_img:
            if ref_img.format != "PNG" or cand_img.format != "PNG":
                return VisualComparisonResult(
                    case_id=baseline.stem,
                    status="BLOCKED",
                    message="比較対象は PNG 形式である必要があります。",
                    baseline_path=str(baseline),
                    candidate_path=str(candidate),
                )
            if expected_size and ref_img.size != expected_size:
                return VisualComparisonResult(
                    case_id=baseline.stem,
                    status="BLOCKED",
                    message=f"正式画像サイズ {ref_img.size} が想定サイズ {expected_size} と一致しません。",
                    baseline_path=str(baseline),
                    candidate_path=str(candidate),
                )
            if ref_img.size != cand_img.size:
                return VisualComparisonResult(
                    case_id=baseline.stem,
                    status="FAIL",
                    message=f"画像サイズが一致しません (baseline={ref_img.size}, candidate={cand_img.size})。",
                    baseline_path=str(baseline),
                    candidate_path=str(candidate),
                )

            delta = ImageChops.difference(ref_img.convert("RGBA"), cand_img.convert("RGBA"))
            mask, *channels = delta.split()
            for ch in channels:
                mask = ImageChops.lighter(mask, ch)
            mask = mask.point(lambda v: 255 if v else 0)
            changed = int(mask.histogram()[255])
            total = ref_img.size[0] * ref_img.size[1]
            ratio = (changed / total) if total > 0 else 0.0

            if changed == 0 or ratio <= max_diff_ratio:
                return VisualComparisonResult(
                    case_id=baseline.stem,
                    status="PASS",
                    message="画像差分は許容範囲内です。" if changed else "全画素が一致しています。",
                    baseline_path=str(baseline),
                    candidate_path=str(candidate),
                    changed_pixels=changed,
                    total_pixels=total,
                )

            diff_out.parent.mkdir(parents=True, exist_ok=True)
            highlighted = ref_img.convert("RGB").point(lambda v: v // 3)
            highlighted.paste((255, 0, 255), (0, 0), mask)
            highlighted.save(diff_out, "PNG")
            return VisualComparisonResult(
                case_id=baseline.stem,
                status="FAIL",
                message=f"{changed}/{total} 画素 ({ratio:.2%}) に差分があります。",
                baseline_path=str(baseline),
                candidate_path=str(candidate),
                diff_path=str(diff_out),
                changed_pixels=changed,
                total_pixels=total,
            )
    except Exception as exc:  # noqa: BLE001
        return VisualComparisonResult(
            case_id=baseline.stem,
            status="BLOCKED",
            message=f"PNG 比較中にエラーが発生しました: {exc}",
            baseline_path=str(baseline),
            candidate_path=str(candidate),
        )


def evaluate_visual_applicability(repo_root: Path) -> VisualComparisonResult | None:
    """UI を持たないプロジェクトでは自動的に NOT_APPLICABLE を返す。"""
    profile = load_project_profile(repo_root)
    if not profile.project.has_ui:
        return VisualComparisonResult(
            case_id="ui-screenshots",
            status="NOT_APPLICABLE",
            message="project.has_ui が false のためスクリーンショット検証は適用対象外です。",
            baseline_path="",
        )
    return None


# === UI ソース指紋・正式画像探索・承認記録読込 ===


def compute_ui_source_fingerprint(repo_root: Path) -> str:
    """UI・画面仕様・正式画像・プロファイル・ソースの現在状態から決定的な指紋を計算する。"""
    profile = load_project_profile(repo_root)
    artifacts_prefix = normalize_rel_path(profile.paths.artifacts_dir).rstrip("/") + "/"
    screens_prefix = normalize_rel_path(profile.paths.screens_dir).rstrip("/") + "/"
    src_prefixes = tuple(normalize_rel_path(s).rstrip("/") + "/" for s in profile.paths.source_roots)

    entries: list[str] = []
    for path in sorted(repo_root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel_obj = path.relative_to(repo_root)
        if any(part in IGNORED_PARTS for part in rel_obj.parts):
            continue
        rel = rel_obj.as_posix()
        if rel.startswith(artifacts_prefix):
            continue
        is_relevant = (
            rel in {"harness.yaml", ".harness/profile.yaml"}
            or rel.startswith(screens_prefix)
            or rel.startswith(src_prefixes)
            or matches_any_glob(rel, profile.protected_paths.screenshots)
            or (path.suffix.lower() in UI_FILE_EXTS and not matches_any_glob(rel, profile.protected_paths.tests))
        )
        if is_relevant:
            entries.append(f"{rel}:{sha256_file(path)}")

    head = get_head_commit(repo_root) if is_git_repo(repo_root) else "no-git"
    payload = json.dumps({"head": head, "files": entries}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def discover_baseline_screenshots(repo_root: Path) -> tuple[list[Path], list[str]]:
    """正式スクリーンショット PNG 一覧と、画面仕様書からリンク切れしている欠損 PNG 一覧を返す。"""
    profile = load_project_profile(repo_root)
    artifacts_prefix = normalize_rel_path(profile.paths.artifacts_dir).rstrip("/") + "/"
    baselines: dict[str, Path] = {}
    missing_baselines: list[str] = []

    for path in sorted(repo_root.rglob("*.png")):
        if not path.is_file() or path.is_symlink():
            continue
        rel_obj = path.relative_to(repo_root)
        if any(part in IGNORED_PARTS for part in rel_obj.parts):
            continue
        rel = rel_obj.as_posix()
        if rel.startswith(artifacts_prefix):
            continue
        if matches_any_glob(rel, profile.protected_paths.screenshots):
            baselines[rel] = path

    screens_dir = repo_root / normalize_rel_path(profile.paths.screens_dir)
    if screens_dir.is_dir():
        for scr_md in sorted(screens_dir.glob("scr-*.md")):
            text = scr_md.read_text(encoding="utf-8", errors="replace")
            for match in MD_IMAGE_RE.finditer(text):
                raw_target = match.group(1).strip().split("#", 1)[0].split("?", 1)[0]
                if not raw_target or raw_target.startswith(("http://", "https://", "data:")):
                    continue
                resolved = (scr_md.parent / raw_target).resolve()
                if not resolved.is_relative_to(repo_root.resolve()):
                    continue
                rel_img = resolved.relative_to(repo_root.resolve()).as_posix()
                if not resolved.is_file():
                    missing_baselines.append(rel_img)
                elif resolved.suffix.lower() == ".png":
                    baselines.setdefault(rel_img, resolved)

    return [baselines[k] for k in sorted(baselines)], sorted(set(missing_baselines))


def _load_active_approval(
    repo_root: Path,
    change_id: str | None,
    *,
    base_ref: str | None = None,
) -> tuple[ApprovalRecord | None, list[str]]:
    profile = load_project_profile(repo_root)
    record, _, load_issues = _find_matching_approval_record(
        repo_root, profile, change_id=change_id, base_ref=base_ref
    )
    if load_issues:
        return None, [f"[{iss.code}] {iss.path}: {iss.message}" for iss in load_issues]
    if record is None:
        return None, []
    integrity_issues = verify_approval_record_integrity(record, profile)
    if integrity_issues and record.status in ("approved", "partially_approved"):
        return record, [f"[{iss.code}] {iss.path}: {iss.message}" for iss in integrity_issues]
    return record, []


def _resolve_candidate_path(repo_root: Path, candidates_dir: Path, baseline: Path) -> Path:
    rel = baseline.relative_to(repo_root)
    nested = candidates_dir / rel
    if nested.is_file():
        return nested
    return candidates_dir / baseline.name


# === 撮影・比較統合パイプライン ===


def run_visual_verification(
    repo_root: Path,
    *,
    run_capture: bool = True,
    change_id: str | None = None,
    strict: bool = True,
    base_ref: str | None = None,
) -> VisualSuiteResult:
    """UI プロジェクトのスクリーンショット撮影・比較・ソース鮮度・承認整合性を実検証する。"""
    applicability = evaluate_visual_applicability(repo_root)
    if applicability is not None:
        return VisualSuiteResult(status="NOT_APPLICABLE", message=applicability.message)

    profile = load_project_profile(repo_root)
    artifacts_root = repo_root / normalize_rel_path(profile.paths.artifacts_dir)
    vis_dir = artifacts_root / "screenshots"
    candidates_dir = vis_dir / "candidates"
    diffs_dir = vis_dir / "diffs"
    report_path = vis_dir / "visual-report.json"

    baselines, missing_baselines = discover_baseline_screenshots(repo_root)
    if missing_baselines:
        return VisualSuiteResult(
            status="FAIL",
            message=f"MISSING_BASELINE_SCREENSHOT: 画面仕様が参照する正式画像がありません: {', '.join(missing_baselines)}",
        )
    if not baselines:
        return VisualSuiteResult(
            status="NOT_RUN" if strict else "BLOCKED",
            message="project.has_ui=true ですが正式スクリーンショット（PNG）が登録されていません。",
        )

    current_fp = compute_ui_source_fingerprint(repo_root)
    approval, approval_errors = _load_active_approval(repo_root, change_id, base_ref=base_ref)
    if approval_errors:
        return VisualSuiteResult(
            status="FAIL",
            message="; ".join(approval_errors),
            ui_source_fingerprint=current_fp,
        )
    approved_shots = (
        {
            normalize_rel_path(sc.path)
            for sc in approval.screenshot_changes
            if matches_any_glob(normalize_rel_path(sc.path), approval.approved_paths)
            and not matches_any_glob(normalize_rel_path(sc.path), approval.rejected_paths)
        }
        if approval and approval.status in ("approved", "partially_approved")
        else set()
    )

    cases: list[VisualComparisonResult] = []
    evidence_paths: list[Path] = []
    case_records: list[dict[str, Any]] = []

    if run_capture and profile.commands.screenshot_capture:
        # 古い候補・差分画像の再利用を防ぐため、撮影前に必ずクリアする
        for d in (candidates_dir, diffs_dir):
            if d.is_dir():
                shutil.rmtree(d)
            d.mkdir(parents=True, exist_ok=True)

        cap_log = vis_dir / "capture.log"
        cap_res = run_safe_command(
            repo_root,
            profile.commands.screenshot_capture,
            adapter_type="ScreenshotProvider",
            adapter_name="generic-command",
            log_path=cap_log,
            timeout_seconds=profile.timeouts.command_seconds,
            profile=profile,
        )
        if cap_log.is_file():
            evidence_paths.append(cap_log)
        if cap_res.status != "PASS":
            return VisualSuiteResult(
                status=cap_res.status,
                message=f"スクリーンショット自動撮影に失敗しました: {cap_res.error_message}",
                evidence_paths=evidence_paths,
                ui_source_fingerprint=current_fp,
            )

        for baseline in baselines:
            base_rel = baseline.relative_to(repo_root).as_posix()
            candidate = _resolve_candidate_path(repo_root, candidates_dir, baseline)
            diff_out = diffs_dir / f"{baseline.stem}-diff.png"
            if not candidate.is_file():
                comp = VisualComparisonResult(
                    case_id=baseline.stem,
                    status="FAIL",
                    message=f"MISSING_SCREENSHOT_CANDIDATE: 撮影候補画像が生成されませんでした ({candidate.name})。",
                    baseline_path=base_rel,
                    candidate_path=candidate.relative_to(repo_root).as_posix(),
                )
            else:
                comp = compare_png_images(baseline, candidate, diff_out)
                comp.baseline_path = base_rel
                comp.candidate_path = candidate.relative_to(repo_root).as_posix()
                if comp.diff_path:
                    diff_file = Path(comp.diff_path)
                    if diff_file.is_file():
                        comp.diff_path = diff_file.relative_to(repo_root).as_posix()
                        evidence_paths.append(diff_file)
            cases.append(comp)
            case_records.append(
                {
                    "case_id": comp.case_id,
                    "status": comp.status,
                    "message": comp.message,
                    "baseline_path": base_rel,
                    "baseline_sha256": sha256_file(baseline),
                    "candidate_path": comp.candidate_path,
                    "candidate_sha256": sha256_file(candidate) if candidate.is_file() else None,
                    "diff_path": comp.diff_path,
                    "changed_pixels": comp.changed_pixels,
                    "total_pixels": comp.total_pixels,
                }
            )

        all_cases_pass = all(c.status == "PASS" for c in cases)
        payload = {
            "ok": all_cases_pass,
            "executed_at": datetime.now(UTC).isoformat(),
            "base_commit": get_head_commit(repo_root) if is_git_repo(repo_root) else None,
            "ui_source_fingerprint": current_fp,
            "capture_executed": True,
            "cases": case_records,
        }
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        evidence_paths.append(report_path)
    else:
        # 撮影コマンド未設定または --no-capture 時は、現ソース指紋と一致する最新レポートのみ許可
        if not report_path.is_file():
            return VisualSuiteResult(
                status="NOT_RUN",
                message=(
                    "SCREENSHOT_COMPARISON_NOT_RUN: project.has_ui=true ですがスクリーンショット撮影・比較が未実行です。"
                    "commands.screenshot_capture を設定するか `guarded-harness visual verify` を実行してください。"
                ),
                ui_source_fingerprint=current_fp,
            )
        try:
            saved = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return VisualSuiteResult(
                status="FAIL",
                message=f"visual-report.json の読み込みに失敗しました: {exc}",
                report_path=report_path,
                evidence_paths=[report_path],
                ui_source_fingerprint=current_fp,
            )

        evidence_paths.append(report_path)
        if saved.get("ui_source_fingerprint") != current_fp:
            return VisualSuiteResult(
                status="FAIL",
                message="STALE_VISUAL_RESULT: UI/画面仕様/ソース変更後にスクリーンショット比較が再実行されていません。",
                report_path=report_path,
                evidence_paths=evidence_paths,
                ui_source_fingerprint=current_fp,
            )

        exec_raw = saved.get("executed_at")
        if not exec_raw:
            return VisualSuiteResult(
                status="FAIL",
                message="STALE_VISUAL_RESULT: visual-report.json に実行日時がありません。",
                report_path=report_path,
                evidence_paths=evidence_paths,
                ui_source_fingerprint=current_fp,
            )
        exec_dt = datetime.fromisoformat(str(exec_raw))
        now_dt = datetime.now(UTC)
        if exec_dt.tzinfo is None or not (
            now_dt - timedelta(hours=profile.gates.evidence_max_age_hours) <= exec_dt <= now_dt + timedelta(minutes=2)
        ):
            return VisualSuiteResult(
                status="FAIL",
                message="STALE_VISUAL_RESULT: スクリーンショット検証結果の有効期限を超過しています。",
                report_path=report_path,
                evidence_paths=evidence_paths,
                ui_source_fingerprint=current_fp,
            )

        saved_by_base = {str(item.get("baseline_path", "")): item for item in saved.get("cases", [])}
        for baseline in baselines:
            base_rel = baseline.relative_to(repo_root).as_posix()
            entry = saved_by_base.get(base_rel)
            if not entry:
                return VisualSuiteResult(
                    status="FAIL",
                    message=f"MISSING_SCREENSHOT_CANDIDATE: 正式画像 '{base_rel}' の比較結果がレポートに含まれていません。",
                    report_path=report_path,
                    evidence_paths=evidence_paths,
                    ui_source_fingerprint=current_fp,
                )
            cand_rel = entry.get("candidate_path")
            cand_file = (repo_root / cand_rel) if cand_rel else None
            if (
                entry.get("baseline_sha256") != sha256_file(baseline)
                or cand_file is None
                or not cand_file.is_file()
                or entry.get("candidate_sha256") != sha256_file(cand_file)
            ):
                return VisualSuiteResult(
                    status="FAIL",
                    message=f"STALE_VISUAL_RESULT: 比較対象画像 '{base_rel}' が検証後に変更または欠損しています。",
                    report_path=report_path,
                    evidence_paths=evidence_paths,
                    ui_source_fingerprint=current_fp,
                )
            cases.append(
                VisualComparisonResult(
                    case_id=str(entry.get("case_id", baseline.stem)),
                    status=entry.get("status", "BLOCKED"),
                    message=str(entry.get("message", "")),
                    baseline_path=base_rel,
                    candidate_path=cand_rel,
                    diff_path=entry.get("diff_path"),
                    changed_pixels=int(entry.get("changed_pixels", 0)),
                    total_pixels=int(entry.get("total_pixels", 0)),
                )
            )

    # 比較結果および承認状態との整合性判定
    blocked_cases = [c for c in cases if c.status == "BLOCKED"]
    if blocked_cases:
        return VisualSuiteResult(
            status="BLOCKED",
            message="; ".join(c.message for c in blocked_cases),
            report_path=report_path,
            cases=cases,
            evidence_paths=evidence_paths,
            ui_source_fingerprint=current_fp,
        )

    failed_cases = [c for c in cases if c.status != "PASS"]
    if failed_cases:
        msgs: list[str] = []
        for c in failed_cases:
            if c.changed_pixels > 0 and c.baseline_path in approved_shots:
                msgs.append(
                    f"SCREENSHOT_BASELINE_UPDATE_PENDING ({c.baseline_path}): {c.message} "
                    "検収後に `guarded-harness visual promote` で正式画像を更新してください。"
                )
            elif c.changed_pixels > 0:
                msgs.append(f"UNAPPROVED_VISUAL_DIFF ({c.baseline_path}): {c.message}")
            else:
                msgs.append(f"{c.baseline_path}: {c.message}")
        return VisualSuiteResult(
            status="FAIL",
            message="; ".join(msgs),
            report_path=report_path,
            cases=cases,
            evidence_paths=evidence_paths,
            ui_source_fingerprint=current_fp,
        )

    # 承認記録でスクリーンショット更新が承認されているのに、正式画像が開始時から未更新のままの場合は更新漏れとして検出
    if approval and approved_shots:
        not_updated: list[str] = []
        for shot_rel in sorted(approved_shots):
            target = repo_root / shot_rel
            base_hash = approval.protected_baseline_hashes.get(shot_rel)
            if base_hash and target.is_file() and sha256_file(target) == base_hash:
                not_updated.append(shot_rel)
        if not_updated:
            return VisualSuiteResult(
                status="FAIL",
                message=(
                    f"APPROVED_SCREENSHOT_NOT_UPDATED: 承認された正式画像の更新が未反映です: {', '.join(not_updated)}"
                ),
                report_path=report_path,
                cases=cases,
                evidence_paths=evidence_paths,
                ui_source_fingerprint=current_fp,
            )

    return VisualSuiteResult(
        status="PASS",
        message=f"スクリーンショット {len(cases)} 件を実撮影・RGBA比較で検証通過",
        report_path=report_path,
        cases=cases,
        evidence_paths=evidence_paths,
        ui_source_fingerprint=current_fp,
    )


def promote_approved_screenshots(
    repo_root: Path,
    *,
    change_id: str,
    accepted_by: str,
    acceptance_note: str = "",
) -> dict[str, Any]:
    """承認済みかつ検収確認済みの撮影候補画像を正式画像へ昇格し、画面仕様更新状態を確認する。"""
    profile = load_project_profile(repo_root)
    app_path = approval_file_path(repo_root, change_id, profile)
    if not app_path.is_file():
        raise FileNotFoundError(f"承認記録が存在しません: {app_path}")
    record = ApprovalRecord.model_validate(json.loads(app_path.read_text(encoding="utf-8")))
    integrity_issues = verify_approval_record_integrity(record, profile)
    if integrity_issues:
        raise ValueError("; ".join(f"[{iss.code}] {iss.path}: {iss.message}" for iss in integrity_issues))
    if not record.screenshot_changes:
        raise ValueError("承認記録に screenshot_changes が含まれていません。")
    approved_entries = [
        sc
        for sc in record.screenshot_changes
        if matches_any_glob(normalize_rel_path(sc.path), record.approved_paths)
        and not matches_any_glob(normalize_rel_path(sc.path), record.rejected_paths)
    ]
    if not approved_entries:
        raise ValueError("PARTIAL_APPROVAL_REJECTED: 承認済みのスクリーンショット更新対象がありません。")
    if profile.approval_guard.forbid_self_approval and is_forbidden_approver(accepted_by, record, profile):
        raise ValueError(f"SELF_APPROVAL_FORBIDDEN: 検収者 '{accepted_by}' では正式画像を更新できません。")

    artifacts_root = repo_root / normalize_rel_path(profile.paths.artifacts_dir)
    vis_dir = artifacts_root / "screenshots"
    candidates_dir = vis_dir / "candidates"
    report_path = vis_dir / "visual-report.json"
    if not report_path.is_file():
        raise FileNotFoundError("visual-report.json が存在しません。先に `guarded-harness visual verify` を実行してください。")

    saved = json.loads(report_path.read_text(encoding="utf-8"))
    current_fp = compute_ui_source_fingerprint(repo_root)
    if saved.get("ui_source_fingerprint") != current_fp:
        raise ValueError("STALE_VISUAL_RESULT: 撮影後にソースまたは仕様が変更されています。再撮影・再比較を実行してください。")

    promoted: list[str] = []
    screen_warnings: list[str] = []
    changed_map, _ = (
        collect_changed_entries(repo_root, base_commit=record.base_commit)
        if is_git_repo(repo_root)
        else ({}, "")
    )
    screens_prefix = normalize_rel_path(profile.paths.screens_dir).rstrip("/") + "/"

    for sc in approved_entries:
        shot_rel = normalize_rel_path(sc.path)
        baseline = ensure_within_repo(repo_root, shot_rel, forbid_symlinks=True)
        cand = _resolve_candidate_path(repo_root, candidates_dir, baseline)
        if not cand.is_file():
            raise FileNotFoundError(f"昇格対象の撮影候補画像が見つかりません: {cand}")
        baseline.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cand, baseline)
        promoted.append(shot_rel)

        scr_md_rel = f"{screens_prefix}{sc.screen_id.strip().lower()}.md"
        if (repo_root / scr_md_rel).is_file() and scr_md_rel not in changed_map:
            screen_warnings.append(f"画面仕様書 '{scr_md_rel}' が未更新です。変更内容を反映してください。")

    promo_log = vis_dir / f"promotion-{change_id}.json"
    promo_payload = {
        "change_id": change_id,
        "accepted_by": accepted_by.strip(),
        "acceptance_note": acceptance_note.strip(),
        "promoted_paths": promoted,
        "promoted_at": datetime.now(UTC).isoformat(),
        "source_fingerprint_before_promote": current_fp,
    }
    promo_log.write_text(json.dumps(promo_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    # 正式画像更新後の状態で再比較し、visual-report.json を最新基線ハッシュで確定させる
    post_res = run_visual_verification(repo_root, run_capture=True, change_id=change_id, strict=True)
    return {
        "promoted_paths": promoted,
        "promotion_log": promo_log.relative_to(repo_root).as_posix(),
        "post_verify_status": post_res.status,
        "post_verify_message": post_res.message,
        "screen_spec_warnings": screen_warnings,
    }
