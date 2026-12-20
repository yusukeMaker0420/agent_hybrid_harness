"""既存プロジェクトへの安全な導入（init）・更新（update）・撤去（uninstall）エンジン。

@file src/harness/installation/installer.py
@description 対象プロジェクトの自動調査、既存設定（AGENTS.md / スキル等）との競合検出、
    ドライラン、自動バックアップ、冪等な導入、プロジェクト固有設定・個人モデル設定・
    正式仕様・テストを保護した更新とロールバック、およびハーネス追加物のみの安全撤去を提供する。

Why:
    要件32「既存プロジェクトへの導入と撤去が容易である」「インストールを複数回実行しても
    重複設定が増えない」「撤去時にプロジェクト本体や正式仕様・テストを削除しない」を
    マニフェスト追跡とマーカーブロック管理で確実に担保するため。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from harness import HARNESS_NAME, __version__
from harness.adapters.agent_tools import sync_all_tools
from harness.core.config import harness_package_root, load_project_profile, resolve_profile_path
from harness.core.paths import ensure_within_repo, normalize_rel_path, sha256_file
from harness.core.profile_detector import DetectionReport, detect_project_profile

MANIFEST_REL = Path(".harness/install-manifest.json")
MARKER_BEGIN = "<!-- BEGIN GUARDED-AI-DEV-HARNESS -->"
MARKER_END = "<!-- END GUARDED-AI-DEV-HARNESS -->"


@dataclass
class InstallPlanReport:
    """init / update / uninstall の実行結果およびドライラン計画。"""

    action: str
    dry_run: bool
    ok: bool
    harness_version: str
    previous_version: str | None = None
    created_files: list[str] = field(default_factory=list)
    updated_files: list[str] = field(default_factory=list)
    removed_files: list[str] = field(default_factory=list)
    preserved_files: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    backup_dir: str | None = None
    warnings: list[str] = field(default_factory=list)
    detection: DetectionReport | None = None


# === AGENTS.md の冪等マーカー管理 ===


def render_agents_md_block(
    project_name: str,
    specs_dir: str = "docs/specs",
    *,
    changes_dir: str = "docs/changes",
    screens_dir: str = "docs/screens",
    contracts_dir: str = "docs/contracts",
    has_ui: bool = True,
    has_contracts: bool = True,
) -> str:
    """AGENTS.md に埋め込む最小核ブロック（常時読込コンテキストを肥大化させない）。

    Why:
        AIエージェントが開発開始時に参照する仕様書・変更記録・画面仕様・契約のパスを
        harness.yaml の実設定と一致させ、docs/ 統一構成や既存 OpenSpec 構成のどちらでも
        正しい参照先だけを案内するため。
    """
    refs = [
        f"- 正式仕様正本: `{specs_dir}/`",
        f"- 変更提案・承認記録: `{changes_dir}/`",
    ]
    if has_ui:
        refs.append(f"- 画面仕様・正式画像: `{screens_dir}/`")
    if has_contracts:
        refs.append(f"- API・データ契約: `{contracts_dir}/`")
    refs.extend(
        [
            "- プロジェクトプロファイル: `harness.yaml`",
            "- モデル設定（ローカル上書き可）: `.harness/config/models.yaml`（個人設定は `.harness/models.local.yaml`）",
            "- 共通スキル正本: `.agents/skills/`（編集後は `guarded-harness sync` を実行）",
            "- 領域別詳細規範: `.harness/rules/`（ルーター指示に従い必要分のみ参照）",
        ]
    )
    return "\n".join(
        [
            MARKER_BEGIN,
            f"# {project_name} — Guarded AI Autonomous Development Harness",
            "",
            "AIエージェント共通の最小ルール核です。詳細規範・スキル・テンプレートは毎回全件読み込まず、`guarded-harness route` に従って必要なものだけ段階的に読み込んでください。",
            "",
            "## 最重要ルール（絶対遵守）",
            "1. **開発ルーター起動**: 作業開始時は `guarded-harness route --prompt \"<依頼>\"` でルート（FAST / STANDARD / STRICT / RECOVERY / REFACTOR）と今回必要な Rules / Skills / Templates を特定する。",
            "2. **仕様・テスト・正式画像の一括承認必須**: `harness.yaml` の `protected_paths`（正式仕様、画面仕様、DB/API契約、テストコード、正式画像、品質ゲート、ガード自身）の追加・変更・削除は、必ず調査後に変更案を一括提示し、人間の明示承認を得てから行う。最初の依頼のみを詳細承認とみなさない。",
            "3. **AI自己承認の禁止**: AI・サブエージェントによる承認記録の自己生成や無断緩和、未確認仕様（`UNKNOWN`）の推測実装を禁止する。",
            "   - 編集予定パスが判明したら `route --paths` で再判定する。保護対象は `change-approval-batch` に従い提案を保存し、チャットでユーザーに承認を質問して回答を待つ。承認後は実ファイルに反映し、`guarded-harness approval check --change-id <ID> --require-applied` を実行する。",
            "4. **承認範囲内の自律実行**: 人間の承認取得後は同じ確認を繰り返さず承認範囲内で自律開発し、範囲外が必要になった場合のみ停止して追加承認を求める。",
            "5. **機械的品質ゲートの必須通過**: 完了報告前に必ず `guarded-harness validate --strict` を通過させる。変更IDがある場合は同じ `--change-id <ID>` を必ず指定する。未実行・0件・結果欠損を合格扱いしない。",
            "6. **危険操作の禁止**: 本番環境/本番DB/クラウド/IAM変更、破壊的Git操作、無断push、シークレット外部送信、作業ディレクトリ外編集、デスクトップ入力奪取を禁止する。",
            "",
            "## 主な参照先",
            *refs,
            MARKER_END,
        ]
    )


def merge_agents_md_idempotent(existing_text: str, block: str) -> str:
    """既存 AGENTS.md のユーザー独自記述を保持したままハーネスブロックを冪等に挿入・更新する。"""
    if MARKER_BEGIN in existing_text and MARKER_END in existing_text:
        before, rest = existing_text.split(MARKER_BEGIN, 1)
        _, after = rest.split(MARKER_END, 1)
        merged = before.rstrip("\n")
        if merged:
            merged += "\n\n"
        merged += block
        if after.strip():
            merged += "\n\n" + after.lstrip("\n")
        return merged.rstrip("\n") + "\n"
    if not existing_text.strip():
        return block + "\n"
    return existing_text.rstrip("\n") + "\n\n" + block + "\n"


def strip_agents_md_block(existing_text: str) -> str:
    """AGENTS.md からハーネスブロックのみを安全に除去し、元々の記述を残す。"""
    if MARKER_BEGIN not in existing_text or MARKER_END not in existing_text:
        return existing_text
    before, rest = existing_text.split(MARKER_BEGIN, 1)
    _, after = rest.split(MARKER_END, 1)
    combined = (before.rstrip("\n") + "\n\n" + after.lstrip("\n")).strip()
    return (combined + "\n") if combined else ""


# === 同梱資産の列挙 ===


def _collect_bundled_assets() -> dict[str, Path]:
    """ハーネス本体に同梱された共通設定・役割・ワークフロー・ルール・スキル・テンプレートを列挙する。"""
    pkg_root = harness_package_root()
    mapping: dict[str, Path] = {}

    dir_pairs = [
        (pkg_root / "agents", ".harness/agents"),
        (pkg_root / "workflows", ".harness/workflows"),
        (pkg_root / "templates", ".harness/templates"),
        (pkg_root / "rules", ".harness/rules"),
        (pkg_root / "skills", ".agents/skills"),
    ]
    for src_dir, dst_prefix in dir_pairs:
        if not src_dir.is_dir():
            continue
        for file_path in sorted(src_dir.rglob("*")):
            if file_path.is_file():
                rel = f"{dst_prefix}/{file_path.relative_to(src_dir).as_posix()}"
                mapping[rel] = file_path

    single_pairs = [
        (pkg_root / "profiles" / "models.default.yaml", ".harness/config/models.yaml"),
        (pkg_root / "profiles" / "context-routing.default.yaml", ".harness/config/context-routing.yaml"),
        (pkg_root / "integrations" / "external-sources.yaml", ".harness/config/external-sources.yaml"),
        (pkg_root / "installers" / "pre-commit.sh", ".githooks/pre-commit"),
        (pkg_root / "installers" / "project-ci.yml", ".github/workflows/guarded-harness-gate.yml"),
    ]
    for src, dst in single_pairs:
        if src.is_file():
            mapping[dst] = src

    return mapping


def _render_profile_yaml(detection: DetectionReport) -> str:
    data = detection.profile.model_dump(mode="json")
    header = (
        "# === guarded-ai-dev-harness Project Profile ===\n"
        "# Generated by `guarded-harness init`. Customize commands and protected_paths for your project.\n\n"
    )
    return header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def _backup_file(target_root: Path, rel_path: str, backup_root: Path) -> None:
    src = target_root / rel_path
    if not src.is_file():
        return
    dst = backup_root / rel_path
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


# === init（導入） ===


def init_project(
    target_root: Path,
    *,
    dry_run: bool = False,
    force_profile: bool = False,
) -> InstallPlanReport:
    """既存または新規プロジェクトへハーネスを安全・冪等に導入する。"""
    root = target_root.resolve()
    detection = detect_project_profile(root)
    assets = _collect_bundled_assets()

    report = InstallPlanReport(
        action="init",
        dry_run=dry_run,
        ok=True,
        harness_version=__version__,
        detection=detection,
    )

    manifest_path = root / MANIFEST_REL
    existing_manifest: dict[str, Any] = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    )
    existing_managed: set[str] = set(existing_manifest.get("managed_files", []))

    # 競合・既存ファイルの事前検査
    agents_md = root / "AGENTS.md"
    agents_existed_before_harness = agents_md.is_file() and (MARKER_BEGIN not in agents_md.read_text(encoding="utf-8", errors="replace"))
    if agents_existed_before_harness:
        report.conflicts.append("AGENTS.md（既存内容を保持しつつハーネスブロックを追記し、元ファイルをバックアップします）")

    profile_path = root / "harness.yaml"
    if profile_path.is_file() and not force_profile:
        report.preserved_files.append("harness.yaml")
    else:
        (report.updated_files if profile_path.is_file() else report.created_files).append("harness.yaml")

    for rel, src in assets.items():
        dst = root / rel
        if not dst.is_file():
            report.created_files.append(rel)
        elif dst.read_bytes() != src.read_bytes():
            if rel not in existing_managed:
                report.conflicts.append(f"{rel}（既存ファイルと内容が異なります。バックアップ後に更新されます）")
            report.updated_files.append(rel)
        else:
            report.preserved_files.append(rel)

    agents_block = render_agents_md_block(
        detection.profile.project.name,
        detection.profile.paths.specs_dir,
        changes_dir=detection.profile.paths.changes_dir,
        screens_dir=detection.profile.paths.screens_dir,
        contracts_dir=detection.profile.paths.contracts_dir,
        has_ui=detection.profile.project.has_ui,
        has_contracts=detection.profile.project.has_api or detection.profile.project.has_database,
    )
    if not agents_md.is_file():
        report.created_files.append("AGENTS.md")
    else:
        cur_text = agents_md.read_text(encoding="utf-8", errors="replace")
        if merge_agents_md_idempotent(cur_text, agents_block) != cur_text:
            report.updated_files.append("AGENTS.md")
        else:
            report.preserved_files.append("AGENTS.md")

    if dry_run:
        return report

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_root = root / ".harness" / "backup" / f"init-{stamp}"
    backed_up: dict[str, str] = dict(existing_manifest.get("backed_up_files", {}))

    # 1. harness.yaml 配置（既存がある場合は保護）
    if not profile_path.is_file() or force_profile:
        if profile_path.is_file():
            _backup_file(root, "harness.yaml", backup_root)
            backed_up.setdefault("harness.yaml", f".harness/backup/init-{stamp}/harness.yaml")
        profile_path.write_text(_render_profile_yaml(detection), encoding="utf-8", newline="\n")

    # 2. 同梱資産の配置
    managed_files: set[str] = set(existing_managed)
    if not (profile_path.is_file() and "harness.yaml" in report.preserved_files):
        managed_files.add("harness.yaml")

    for rel, src in assets.items():
        dst = ensure_within_repo(root, rel, forbid_symlinks=True)
        if dst.is_file() and dst.read_bytes() != src.read_bytes() and rel not in existing_managed:
            _backup_file(root, rel, backup_root)
            backed_up.setdefault(rel, f".harness/backup/init-{stamp}/{rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        managed_files.add(rel)

    # 3. AGENTS.md の冪等マージ
    if agents_md.is_file():
        cur_text = agents_md.read_text(encoding="utf-8", errors="replace")
        if agents_existed_before_harness:
            _backup_file(root, "AGENTS.md", backup_root)
            backed_up.setdefault("AGENTS.md", f".harness/backup/init-{stamp}/AGENTS.md")
        merged = merge_agents_md_idempotent(cur_text, agents_block)
        agents_md.write_text(merged, encoding="utf-8", newline="\n")
    else:
        agents_md.write_text(agents_block + "\n", encoding="utf-8", newline="\n")
        managed_files.add("AGENTS.md")

    # 4. 最小の仕様ディレクトリ作成（既存を壊さない）
    for rel_dir in (
        detection.profile.paths.specs_dir,
        detection.profile.paths.changes_dir,
    ):
        d = ensure_within_repo(root, rel_dir, forbid_symlinks=True)
        d.mkdir(parents=True, exist_ok=True)

    # 5. AIツールアダプター同期 & 整合性マニフェスト生成
    sync_res = sync_all_tools(root, check_only=False)
    if not sync_res.ok:
        report.warnings.extend(sync_res.errors)

    # 6. インストールマニフェスト保存（撤去・更新時の追跡正本）
    manifest_payload = {
        "schema_version": 1,
        "harness_name": HARNESS_NAME,
        "harness_version": __version__,
        "installed_at": existing_manifest.get("installed_at") or datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
        "agents_md_existed_before_install": existing_manifest.get(
            "agents_md_existed_before_install", agents_existed_before_harness
        ),
        "managed_files": sorted(managed_files),
        "generated_dirs": [".cursor/rules", ".cursor/skills"],
        "backed_up_files": backed_up,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    if backup_root.is_dir():
        report.backup_dir = backup_root.relative_to(root).as_posix()
    return report


# === update（更新・固有設定保護・失敗時ロールバック） ===


def update_project(
    target_root: Path,
    *,
    dry_run: bool = False,
    approve_guard_update: bool = False,
) -> InstallPlanReport:
    """導入済みハーネスを安全に更新する。プロジェクト固有設定・個人モデル設定・仕様・テストは保護する。"""
    root = target_root.resolve()
    manifest_path = root / MANIFEST_REL
    if not manifest_path.is_file():
        return InstallPlanReport(
            action="update",
            dry_run=dry_run,
            ok=False,
            harness_version=__version__,
            warnings=["ハーネスが未導入です（`.harness/install-manifest.json` が見つかりません）。先に `init` を実行してください。"],
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    prev_version = str(manifest.get("harness_version", "unknown"))
    assets = _collect_bundled_assets()

    profile = load_project_profile(root) if resolve_profile_path(root) else detect_project_profile(root).profile
    specs_glob = f"{normalize_rel_path(profile.paths.specs_dir).rstrip('/')}/**"
    report = InstallPlanReport(
        action="update",
        dry_run=dry_run,
        ok=True,
        harness_version=__version__,
        previous_version=prev_version,
        preserved_files=["harness.yaml", ".harness/models.local.yaml", "models.local.yaml", specs_glob],
    )

    pending_changes: list[tuple[str, Path]] = []
    guard_changes: list[str] = []

    for rel, src in assets.items():
        dst = root / rel
        if not dst.is_file():
            report.created_files.append(rel)
            pending_changes.append((rel, src))
        elif sha256_file(dst) != sha256_file(src):
            report.updated_files.append(rel)
            pending_changes.append((rel, src))
            if rel.startswith((".harness/rules/", ".githooks/", ".harness/config/", ".github/workflows/")):
                guard_changes.append(rel)

    if guard_changes and not approve_guard_update and not dry_run:
        report.ok = False
        report.conflicts.extend(guard_changes)
        report.warnings.append(
            "ガード設定または規範ファイルの更新が含まれるため停止しました。"
            "差分を確認のうえ `--approve-guard-update` を指定して更新してください。"
        )
        return report

    if dry_run or not pending_changes:
        return report

    # ロールバック用バックアップを取得してから適用
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_root = root / ".harness" / "backup" / f"update-{stamp}"
    touched_new: list[Path] = []
    backed_paths: list[str] = []

    try:
        for rel, src in pending_changes:
            dst = ensure_within_repo(root, rel, forbid_symlinks=True)
            if dst.is_file():
                _backup_file(root, rel, backup_root)
                backed_paths.append(rel)
            else:
                touched_new.append(dst)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        managed = set(manifest.get("managed_files", []))
        managed.update(rel for rel, _ in pending_changes)
        manifest["harness_version"] = __version__
        manifest["updated_at"] = datetime.now(UTC).isoformat()
        manifest["managed_files"] = sorted(managed)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

        sync_all_tools(root, check_only=False)
        if backup_root.is_dir():
            report.backup_dir = backup_root.relative_to(root).as_posix()
        return report
    except Exception as exc:  # noqa: BLE001
        # 更新失敗時はバックアップから復元
        for rel in backed_paths:
            bsrc = backup_root / rel
            if bsrc.is_file():
                shutil.copy2(bsrc, root / rel)
        for new_file in touched_new:
            if new_file.is_file():
                new_file.unlink()
        report.ok = False
        report.warnings.append(f"更新中にエラーが発生したため更新前状態へ復元しました: {exc}")
        return report


# === uninstall（安全な撤去・本体/仕様/テスト保護） ===


def uninstall_project(
    target_root: Path,
    *,
    dry_run: bool = False,
    remove_profile: bool = False,
) -> InstallPlanReport:
    """ハーネスが追加したファイルのみを撤去し、プロジェクト本体・正式仕様・テスト・元設定を保護する。"""
    root = target_root.resolve()
    manifest_path = root / MANIFEST_REL
    if not manifest_path.is_file():
        return InstallPlanReport(
            action="uninstall",
            dry_run=dry_run,
            ok=False,
            harness_version=__version__,
            warnings=["導入マニフェスト（.harness/install-manifest.json）が見つかりません。安全のため手動撤去を避け停止しました。"],
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    managed_files: list[str] = list(manifest.get("managed_files", []))
    backed_up: dict[str, str] = dict(manifest.get("backed_up_files", {}))
    agents_existed = bool(manifest.get("agents_md_existed_before_install", False))

    profile = load_project_profile(root) if resolve_profile_path(root) else detect_project_profile(root).profile
    specs_glob = f"{normalize_rel_path(profile.paths.specs_dir).rstrip('/')}/**"
    report = InstallPlanReport(
        action="uninstall",
        dry_run=dry_run,
        ok=True,
        harness_version=__version__,
        previous_version=str(manifest.get("harness_version", "")),
        preserved_files=[specs_glob, "tests/**", "src/**"],
    )

    to_remove: list[str] = []
    for rel in managed_files:
        if rel == "harness.yaml" and not remove_profile:
            report.preserved_files.append("harness.yaml")
            continue
        if rel == "AGENTS.md" and agents_existed:
            continue
        if (root / rel).is_file():
            to_remove.append(rel)

    for extra_generated in (
        ".harness/config/skills-index.json",
        ".harness/config/integrity-manifest.sha256",
        ".cursor/rules/00-guarded-harness.mdc",
    ):
        if (root / extra_generated).is_file() and extra_generated not in to_remove:
            to_remove.append(extra_generated)

    report.removed_files = sorted(set(to_remove))
    if agents_existed and (root / "AGENTS.md").is_file():
        report.updated_files.append("AGENTS.md（ハーネスブロックを除去し元内容を保護）")

    if dry_run:
        return report

    # 1. バックアップが存在するファイルは復元、それ以外のハーネス追加ファイルは削除
    for rel in report.removed_files:
        target = ensure_within_repo(root, rel, forbid_symlinks=True)
        backup_rel = backed_up.get(rel)
        if backup_rel and (root / backup_rel).is_file():
            shutil.copy2(root / backup_rel, target)
        elif target.is_file():
            target.unlink()

    # 2. 既存 AGENTS.md からハーネスブロックのみ除去（またはバックアップ復元）
    agents_md = root / "AGENTS.md"
    if agents_existed and agents_md.is_file():
        stripped = strip_agents_md_block(agents_md.read_text(encoding="utf-8", errors="replace"))
        agents_md.write_text(stripped, encoding="utf-8", newline="\n")

    # 3. 自動生成された .cursor/skills・10-*.mdc を撤去
    cursor_skills = root / ".cursor" / "skills"
    if cursor_skills.is_dir():
        shutil.rmtree(cursor_skills)
    cursor_rules = root / ".cursor" / "rules"
    if cursor_rules.is_dir():
        for mdc in cursor_rules.glob("10-*.mdc"):
            mdc.unlink()

    # 4. マニフェスト削除 & 空になったハーネス管理ディレクトリ掃除（backup はユーザー保護のため残す可/空なら削除）
    manifest_path.unlink()
    for rel_dir in (
        ".harness/agents",
        ".harness/workflows",
        ".harness/templates",
        ".harness/rules",
        ".harness/config",
        ".agents/skills",
        ".agents/rules",
        ".agents",
        ".githooks",
        ".github/workflows",
        ".github",
    ):
        d = root / rel_dir
        if d.is_dir():
            for sub in sorted(d.rglob("*"), reverse=True):
                if sub.is_dir() and not any(sub.iterdir()):
                    sub.rmdir()
            if not any(d.iterdir()):
                d.rmdir()

    return report
