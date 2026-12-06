"""正式画像・撮影候補画像・差分画像の比較検証モジュール。

@file src/harness/validation/visual_validator.py
@description PNG 画像の RGBA ピクセル比較と差分ハイライト画像生成を行い、
    正式画像（baseline）、撮影候補画像（candidate）、差分画像（diff）を明確に分離管理する。
    画面を持たないプロジェクト（`project.has_ui: false`）では自動的に適用対象外とする。

Why:
    要件23に基づき、承認なしでの基準画像無断上書きを防止しつつ、
    Pillow 未導入環境でも Core 全体が壊れずに明確な BLOCKED 理由を返せるようにするため。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from harness.core.config import load_project_profile

VisualStatus = Literal["PASS", "FAIL", "BLOCKED", "NOT_APPLICABLE"]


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
