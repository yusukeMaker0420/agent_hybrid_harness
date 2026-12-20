"""設定ファイル・プロジェクトプロファイル・モデル設定の統合ローダー。

@file src/harness/core/config.py
@description 導入先プロジェクトのルート解決、`harness.yaml`（または `.harness/profile.yaml`）の
    読み込みと JSON Schema 検証、およびモデル設定（共通設定 + ローカル上書き `models.local.yaml` +
    ツール標準モデルへの安全なフォールバック）の一元解決を提供する。

Why:
    プロジェクト固有設定とハーネス共通資産を明確に分離し、個人固有のモデル割り当てや
    未確認モデルIDが公開リポジトリへ混入するのを防ぐため。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from harness.core.models import (
    AgentRoleConfig,
    ExternalSourcesManifest,
    ModelsConfig,
    ModelTier,
    ProjectProfile,
)

# === ルート・資産ディレクトリ解決 ===


def harness_package_root() -> Path:
    """wheel 内のパッケージまたはソースツリーから同梱資産のルートを返す。"""
    package_root = Path(__file__).resolve().parents[1]
    if (package_root / "schemas" / "project-profile.schema.json").is_file():
        return package_root
    repo_root = package_root.parent.parent
    if (repo_root / "schemas").is_dir() or (repo_root / "agents").is_dir():
        return repo_root
    return package_root


def find_project_root(start: Path | None = None) -> Path:
    """`harness.yaml` / `.harness/profile.yaml` / `.git` を手がかりに対象プロジェクトルートを解決する。"""
    current = (start or Path.cwd()).resolve()
    for candidate in [current, *current.parents]:
        if (candidate / "harness.yaml").is_file() or (candidate / ".harness" / "profile.yaml").is_file():
            return candidate
    for candidate in [current, *current.parents]:
        if (candidate / ".git").exists():
            return candidate
    return current


def resolve_profile_path(project_root: Path) -> Path | None:
    """プロジェクトプロファイルの実体パスを優先順に探す。"""
    for rel in (Path("harness.yaml"), Path(".harness/profile.yaml")):
        candidate = project_root / rel
        if candidate.is_file():
            return candidate
    return None


# === YAML / JSON 読込 & スキーマ検証 ===


def load_yaml_file(path: Path) -> dict[str, Any]:
    """UTF-8 で YAML マッピングを読み込む。"""
    if not path.is_file():
        raise FileNotFoundError(f"YAML ファイルが見つかりません: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"YAML のルートはマッピング形式である必要があります: {path}")
    return data


def load_json_file(path: Path) -> dict[str, Any]:
    """UTF-8 で JSON オブジェクトを読み込む。"""
    if not path.is_file():
        raise FileNotFoundError(f"JSON ファイルが見つかりません: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"JSON のルートはオブジェクト形式である必要があります: {path}")
    return data


def validate_against_schema(data: dict[str, Any], schema_filename: str) -> None:
    """`schemas/<schema_filename>` が存在する場合、JSON Schema (Draft 2020-12) で検証する。"""
    schema_path = harness_package_root() / "schemas" / schema_filename
    if not schema_path.is_file():
        return
    schema = load_json_file(schema_path)
    jsonschema.validate(instance=data, schema=schema)


# === プロファイル読込 ===


def load_project_profile(project_root: Path, *, allow_default: bool = True) -> ProjectProfile:
    """対象プロジェクトの `harness.yaml` または `.harness/profile.yaml` を読み込んで検証する。"""
    profile_path = resolve_profile_path(project_root)
    if profile_path is None:
        if allow_default:
            return ProjectProfile(project={"name": project_root.name})  # type: ignore[arg-type]
        raise FileNotFoundError(
            f"プロジェクトプロファイル（harness.yaml または .harness/profile.yaml）が見つかりません: {project_root}"
        )
    raw = load_yaml_file(profile_path)
    validate_against_schema(raw, "project-profile.schema.json")
    return ProjectProfile.model_validate(raw)


# === モデル設定一元管理 + ローカル上書き・フォールバック ===


def _deep_merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """辞書を再帰マージする（ローカル上書き設定の適用用）。"""
    merged = dict(base)
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge_dict(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_models_config(project_root: Path) -> ModelsConfig:
    """共通モデル設定とローカル上書き（`models.local.yaml`）を統合ロードする。

    Why:
        公開リポジトリには個人固有のモデル指定やAPIキーを含めず、
        利用者が未設定のままでもツール標準モデル（`tool_default`）で動作する構成を優先する。
    """
    candidates = [
        project_root / ".harness" / "config" / "models.yaml",
        project_root / "profiles" / "models.default.yaml",
        harness_package_root() / "profiles" / "models.default.yaml",
    ]
    base_raw: dict[str, Any] | None = None
    for path in candidates:
        if path.is_file():
            base_raw = load_yaml_file(path)
            break

    if base_raw is None:
        return ModelsConfig()

    # 個人固有のローカル上書き（.gitignore 対象）が存在する場合のみマージ
    for local_override in (
        project_root / ".harness" / "models.local.yaml",
        project_root / "models.local.yaml",
    ):
        if local_override.is_file():
            override_raw = load_yaml_file(local_override)
            base_raw = _deep_merge_dict(base_raw, override_raw)

    validate_against_schema(base_raw, "models-config.schema.json")
    return ModelsConfig.model_validate(base_raw)


def resolve_role_model(
    models_cfg: ModelsConfig,
    role_id: str,
    tool_name: str | None = None,
) -> dict[str, str]:
    """指定役割・AIツールに対する実効モデル指定をフォールバック付きで解決する。"""
    active_tool = tool_name or models_cfg.default_tool
    role_cfg = models_cfg.roles.get(role_id)
    tier: ModelTier = role_cfg.tier if role_cfg else "default"
    fallback_tier: ModelTier = role_cfg.fallback_tier if role_cfg else "default"

    # 1. 役割単位の明示上書き（主に models.local.yaml で設定）
    if role_cfg and role_cfg.model_override:
        return {
            "role": role_id,
            "tool": active_tool,
            "tier": tier,
            "resolved_model": role_cfg.model_override,
            "source": "role_override",
        }

    # 2. ツール別の階層マッピング
    tool_cfg = models_cfg.tools.get(active_tool)
    if tool_cfg:
        mapped = tool_cfg.tier_mapping.get(tier) or tool_cfg.tier_mapping.get(fallback_tier)
        if mapped:
            return {
                "role": role_id,
                "tool": active_tool,
                "tier": tier,
                "resolved_model": mapped,
                "source": "tier_mapping",
            }

    # 3. 安全な標準フォールバック（未確認モデルIDを捏造せずツール標準に委ねる）
    return {
        "role": role_id,
        "tool": active_tool,
        "tier": tier,
        "resolved_model": "tool_default",
        "source": "tool_default",
    }


# === エージェント役割・ワークフロー・外部OSS台帳ローダー ===


def _resolve_asset_dir(project_root: Path, project_rel: str, package_rel: str) -> Path | None:
    """プロジェクト配置を優先し、なければハーネス同梱資産ディレクトリを返す。"""
    for candidate in (project_root / project_rel, harness_package_root() / package_rel):
        if candidate.is_dir():
            return candidate
    return None


def load_agent_roles(project_root: Path) -> dict[str, AgentRoleConfig]:
    """論理エージェント役割定義（`agents/*.yaml`）を全件読み込んで検証する。"""
    agents_dir = _resolve_asset_dir(project_root, ".harness/agents", "agents")
    if agents_dir is None:
        return {}
    roles: dict[str, AgentRoleConfig] = {}
    for path in sorted(agents_dir.glob("*.yaml")):
        role = AgentRoleConfig.model_validate(load_yaml_file(path))
        roles[role.id] = role
    return roles


def load_workflows(project_root: Path) -> dict[str, dict[str, Any]]:
    """ワークフロー定義（`workflows/*.yaml`）を全件読み込む。"""
    wf_dir = _resolve_asset_dir(project_root, ".harness/workflows", "workflows")
    if wf_dir is None:
        return {}
    definitions = {path.stem: load_yaml_file(path) for path in sorted(wf_dir.glob("*.yaml"))}
    for workflow in definitions.values():
        for stage in workflow.get("stages", []):
            if "specship_phase" in stage:
                stage.setdefault("phase", stage.pop("specship_phase"))
    return definitions


def load_external_sources(project_root: Path) -> ExternalSourcesManifest:
    """外部OSS統合マニフェスト（`integrations/external-sources.yaml`）を読み込む。"""
    for path in (
        project_root / ".harness" / "config" / "external-sources.yaml",
        project_root / "integrations" / "external-sources.yaml",
        harness_package_root() / "integrations" / "external-sources.yaml",
    ):
        if path.is_file():
            return ExternalSourcesManifest.model_validate(load_yaml_file(path))
    return ExternalSourcesManifest()
