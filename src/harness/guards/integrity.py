"""プロファイル駆動 SHA-256 整合性検証モジュール（AWS SpecShip Fail-Closed 移植）。

@file src/harness/guards/integrity.py
@description 保護対象の規範・設定・スキル・ガード基盤ファイルの SHA-256 マニフェストを生成し、
    改ざん・欠損・未登録追加・空マニフェスト・シンボリックリンク経由の回避を検出する。

Why:
    参照元の Unity 固定リストを廃止し、ProjectProfile の protected_paths に基づく
    技術非依存の整合性チェックを実現しつつ、SpecShip の Fail-Closed 原則（空マニフェストは常に不合格）
    を維持するため。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from harness.core.config import load_project_profile
from harness.core.paths import ensure_within_repo, matches_any_glob, sha256_file

MANIFEST_REL_PATH = Path(".harness/config/integrity-manifest.sha256")
SHA_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")
IGNORED_PREFIXES = (".git/", ".venv/", "node_modules/", ".pytest_cache/", "__pycache__/", "dist/", "build/")


@dataclass
class IntegrityResult:
    """整合性検証の結果。"""

    ok: bool
    verified_count: int
    errors: list[str]
    manifest_digest: str | None = None


def collect_integrity_targets(repo_root: Path) -> list[Path]:
    """プロファイルの guard_system / gates_and_runners / screenshots に一致する保護ファイルを収集する。"""
    profile = load_project_profile(repo_root)
    pp = profile.protected_paths
    patterns = [*pp.guard_system, *pp.gates_and_runners, *pp.screenshots]
    targets: list[Path] = []

    for path in sorted(repo_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(repo_root).as_posix()
        if rel.startswith(IGNORED_PREFIXES) or rel == MANIFEST_REL_PATH.as_posix():
            continue
        if matches_any_glob(rel, pp.generated_excluded):
            continue
        if matches_any_glob(rel, patterns):
            targets.append(path)
    return targets


def generate_integrity_manifest(repo_root: Path) -> tuple[Path, int, str]:
    """保護対象ファイル群の SHA-256 マニフェストを生成する。"""
    manifest_path = ensure_within_repo(repo_root, MANIFEST_REL_PATH, forbid_symlinks=True)
    files = collect_integrity_targets(repo_root)
    if not files:
        raise RuntimeError("保護対象ファイルが 0 件のため整合性マニフェストを生成できません。")

    lines: list[str] = []
    for file_path in files:
        ensure_within_repo(repo_root, file_path.relative_to(repo_root).as_posix(), forbid_symlinks=True)
        lines.append(f"{sha256_file(file_path)}  {file_path.relative_to(repo_root).as_posix()}")

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return manifest_path, len(lines), sha256_file(manifest_path)


def verify_integrity_manifest(repo_root: Path) -> IntegrityResult:
    """整合性マニフェストをフェイルクローズで検証する。"""
    try:
        manifest_path = ensure_within_repo(repo_root, MANIFEST_REL_PATH, forbid_symlinks=True)
    except ValueError as exc:
        return IntegrityResult(ok=False, verified_count=0, errors=[str(exc)])

    if not manifest_path.is_file():
        return IntegrityResult(
            ok=False,
            verified_count=0,
            errors=[f"整合性マニフェストが存在しません: {MANIFEST_REL_PATH.as_posix()}"],
        )

    raw_lines = [
        line.strip()
        for line in manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not raw_lines:
        return IntegrityResult(
            ok=False,
            verified_count=0,
            errors=["整合性マニフェストに有効なハッシュ行がありません（フェイルクローズ）。"],
        )

    errors: list[str] = []
    verified = 0
    listed_paths: set[str] = set()

    for line in raw_lines:
        match = SHA_LINE_RE.match(line)
        if not match:
            errors.append(f"不正なマニフェスト行形式: {line}")
            continue
        expected_hash, rel_str = match.group(1).lower(), match.group(2).strip()
        relative = PurePosixPath(rel_str)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or "\\" in rel_str
            or ":" in rel_str
            or relative.as_posix() != rel_str
            or rel_str == MANIFEST_REL_PATH.as_posix()
            or rel_str in listed_paths
        ):
            errors.append(f"マニフェストの不正または重複パス: {rel_str}")
            continue
        listed_paths.add(rel_str)
        try:
            target = ensure_within_repo(repo_root, rel_str, forbid_symlinks=True)
        except ValueError as exc:
            errors.append(f"マニフェストの安全でないパス ({rel_str}): {exc}")
            continue
        if not target.is_file():
            errors.append(f"マニフェスト登録ファイルが欠落しています: {rel_str}")
            continue
        if sha256_file(target) != expected_hash:
            errors.append(f"SHA-256 不一致（改ざんまたは未同期変更）: {rel_str}")
            continue
        verified += 1

    current_rel = {p.relative_to(repo_root).as_posix() for p in collect_integrity_targets(repo_root)}
    for untracked in sorted(current_rel - listed_paths):
        errors.append(f"マニフェスト未登録の保護ファイル: {untracked}（sync を実行してください）")

    return IntegrityResult(
        ok=(len(errors) == 0 and verified > 0),
        verified_count=verified,
        errors=errors,
        manifest_digest=sha256_file(manifest_path),
    )
