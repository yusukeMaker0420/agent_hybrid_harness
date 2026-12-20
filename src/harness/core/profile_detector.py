"""既存プロジェクトの技術スタック自動検出モジュール。

@file src/harness/core/profile_detector.py
@description 対象ディレクトリ内のマニフェスト・設定ファイルを非破壊で走査し、
    言語・フレームワーク・プロジェクト種別・推奨テスト/ビルドコマンド・UI/DB/API有無を検出して
    ProjectProfile 候補を生成する。

Why:
    要件27に基づき、導入時の手作業を減らしつつ、不明確な項目は推測で破壊的な設定を
    自動適用せず、確信度と候補として人間へ提示できるようにするため。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from harness.core.models import (
    AcceptanceConfig,
    AcceptanceMethod,
    AdaptersConfig,
    ProjectCommandsConfig,
    ProjectInfo,
    ProjectPathsConfig,
    ProjectProfile,
    ProjectType,
    ProtectedPathsConfig,
)


@dataclass
class DetectionReport:
    """技術スタック検出結果と確認が必要な候補一覧。"""

    profile: ProjectProfile
    detected_signals: list[str] = field(default_factory=list)
    uncertain_items: list[str] = field(default_factory=list)
    confidence: str = "medium"


# === 言語・フレームワーク検出ロジック ===


def _read_json_safe(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def detect_project_profile(project_root: Path) -> DetectionReport:
    """対象プロジェクトの技術スタックを非破壊で検出し、推奨プロファイル候補を返す。"""
    signals: list[str] = []
    uncertain: list[str] = []
    languages: list[str] = []
    frameworks: list[str] = []
    source_roots: list[str] = []
    test_roots: list[str] = []
    test_cmd: list[str] = []
    test_format: str = "exit_code"
    test_results_path: str | None = None
    build_cmd: list[str] = []
    static_cmd: list[str] = []
    optional_adapters: list[str] = []
    has_ui = False
    has_db = False
    has_api = False
    project_type: ProjectType = "other"

    # 1. Python 検出
    pyproject = project_root / "pyproject.toml"
    requirements = project_root / "requirements.txt"
    if pyproject.is_file() or requirements.is_file():
        languages.append("python")
        signals.append("Python manifest detected (pyproject.toml / requirements.txt)")
        py_text = pyproject.read_text(encoding="utf-8", errors="replace").lower() if pyproject.is_file() else ""
        if "fastapi" in py_text or "flask" in py_text or "django" in py_text:
            has_api = True
            for fw in ("fastapi", "flask", "django"):
                if fw in py_text:
                    frameworks.append(fw)
            project_type = "api_server"
        if "sqlalchemy" in py_text or "sqlite" in py_text or "django" in py_text:
            has_db = True
        if (project_root / "src").is_dir():
            source_roots.append("src")
        if (project_root / "tests").is_dir():
            test_roots.append("tests")
        if "pytest" in py_text or (project_root / "tests").is_dir():
            test_cmd = ["python", "-m", "pytest", "-q", "--junitxml=artifacts/test-results/pytest.xml"]
            test_format = "junit_xml"
            test_results_path = "artifacts/test-results/pytest.xml"
        if project_type == "other":
            project_type = "cli" if "[project.scripts]" in py_text else "library"

    # 2. Node.js / JavaScript / TypeScript 検出
    pkg_json = project_root / "package.json"
    if pkg_json.is_file():
        pkg = _read_json_safe(pkg_json)
        deps: dict[str, object] = {}
        for section in ("dependencies", "devDependencies"):
            val = pkg.get(section)
            if isinstance(val, dict):
                deps.update(val)
        is_ts = "typescript" in deps or (project_root / "tsconfig.json").is_file()
        languages.append("typescript" if is_ts else "javascript")
        signals.append("Node.js package.json detected")
        for fw in ("react", "next", "vue", "svelte", "astro", "express", "fastify", "hono"):
            if fw in deps:
                frameworks.append(fw)
        if any(fw in deps for fw in ("react", "next", "vue", "svelte", "astro")) or (project_root / "public").is_dir():
            has_ui = True
            project_type = "web_app"
        if (
            any(fw in deps for fw in ("express", "fastify", "hono"))
            or (project_root / "docs" / "contracts").is_dir()
            or (project_root / "contracts").is_dir()
        ):
            has_api = True
            if project_type == "other":
                project_type = "api_server"
        if any(db_pkg in deps for db_pkg in ("sqlite3", "better-sqlite3", "pg", "mysql2", "prisma", "drizzle-orm")):
            has_db = True
        scripts_raw = pkg.get("scripts")
        scripts: dict[str, object] = scripts_raw if isinstance(scripts_raw, dict) else {}
        if not test_cmd and "test" in scripts:
            test_cmd = ["npm", "test"]
            test_format = "exit_code"
        if not build_cmd and "build" in scripts:
            build_cmd = ["npm", "run", "build"]
        if (project_root / "src").is_dir() and "src" not in source_roots:
            source_roots.append("src")
        for tdir in ("tests", "test", "__tests__"):
            if (project_root / tdir).is_dir() and tdir not in test_roots:
                test_roots.append(tdir)

    # 3. Go 検出
    if (project_root / "go.mod").is_file():
        languages.append("go")
        signals.append("Go module detected (go.mod)")
        if not test_cmd:
            test_cmd = ["go", "test", "-v", "./..."]
        if not build_cmd:
            build_cmd = ["go", "build", "./..."]
        if project_type == "other":
            project_type = "cli"

    # 4. Rust 検出
    if (project_root / "Cargo.toml").is_file():
        languages.append("rust")
        signals.append("Rust crate detected (Cargo.toml)")
        if not test_cmd:
            test_cmd = ["cargo", "test"]
        if not build_cmd:
            build_cmd = ["cargo", "build"]

    # 5. PHP / Laravel 検出
    if (project_root / "composer.json").is_file():
        languages.append("php")
        signals.append("PHP composer.json detected")
        comp = _read_json_safe(project_root / "composer.json")
        req_raw = comp.get("require")
        req: dict[str, object] = req_raw if isinstance(req_raw, dict) else {}
        if "laravel/framework" in req:
            frameworks.append("laravel")
            has_api = True
            has_db = True
            project_type = "web_app"
        if not test_cmd:
            test_cmd = ["vendor/bin/phpunit"]

    # 6. Unity 検出（オプションアダプター候補として提案のみ。Core依存は強制しない）
    if (project_root / "ProjectSettings" / "ProjectVersion.txt").is_file() and (project_root / "Assets").is_dir():
        languages.append("csharp")
        frameworks.append("unity")
        project_type = "game"
        has_ui = True
        optional_adapters.append("unity")
        source_roots.append("Assets/Scripts")
        test_roots.append("Assets/Tests")
        signals.append("Unity project detected (ProjectSettings/ProjectVersion.txt)")

    # 7. OpenAPI / DB / UI 共通シグナル
    if any(project_root.glob("**/openapi*.yaml")) or any(project_root.glob("**/openapi*.yml")) or any(project_root.glob("**/openapi*.json")):
        has_api = True
        signals.append("OpenAPI specification detected")
    if (project_root / "db").is_dir() or any(project_root.glob("**/*.sql")) or any(project_root.glob("**/*.sqlite*")):
        has_db = True
        signals.append("Database schema/migration/SQLite file detected")
    if (project_root / "docs" / "screens").is_dir():
        has_ui = True
        signals.append("Screen specification directory (docs/screens/) detected")

    # 8. 未確定・補完対象の確認
    if not languages:
        languages = ["generic"]
        uncertain.append("使用言語を自動特定できませんでした（languages を手動確認してください）。")
    if not test_cmd:
        uncertain.append("テスト実行コマンドを特定できませんでした（commands.test を設定してください）。")
    if not source_roots:
        source_roots = ["src"]
        uncertain.append("ソースコードルートを既定値 'src' に仮設定しました（paths.source_roots を確認してください）。")
    if not test_roots:
        test_roots = ["tests"]

    # 検収手段の推奨
    methods: list[AcceptanceMethod] = []
    if has_ui:
        methods.append("game" if project_type == "game" else "web_browser")
    if has_api:
        methods.append("api")
    if project_type in ("cli", "library", "other") or not methods:
        methods.append("cli")

    # 9. 既存プロジェクトのレガシー配置（openspec/ ・ ルート contracts/）を自動検出して維持
    specs_dir = "docs/specs"
    changes_dir = "docs/changes"
    contracts_dir = "docs/contracts"
    protected_specs = ["docs/specs/**", "docs/screens/*.md", "docs/overview/**"]
    protected_contracts = [
        "docs/contracts/**",
        "**/openapi*.yaml",
        "**/openapi*.yml",
        "**/openapi*.json",
        "db/migrations/**",
        "**/*.sql",
    ]
    protected_gates = [
        "harness.yaml",
        ".harness/profile.yaml",
        ".harness/config/**/*.yaml",
        ".harness/config/**/*.yml",
        "mkdocs.yml",
    ]
    # Why: 既定値を docs/ 配下に統一したあとも、OpenSpec CLI 併用や既存導入済みリポジトリの
    # 配置を無断で切り替えないため、旧配置のみが存在する場合だけ自動継承する。
    if (project_root / "openspec" / "specs").is_dir() and not (project_root / "docs" / "specs").is_dir():
        specs_dir = "openspec/specs"
        changes_dir = "openspec/changes"
        protected_specs.append("openspec/specs/**")
        protected_gates.append("openspec/config.yaml")
        signals.append("Legacy OpenSpec directory (openspec/specs/) detected; preserving paths")
    if (project_root / "contracts").is_dir() and not (project_root / "docs" / "contracts").is_dir():
        contracts_dir = "contracts"
        protected_contracts.append("contracts/**")
        signals.append("Legacy contracts directory (contracts/) detected; preserving paths")

    # テスト保護パスの調整
    protected_tests = [f"{tr.rstrip('/')}/**" for tr in test_roots]
    for common in ("**/*.test.*", "**/*.spec.*"):
        if common not in protected_tests:
            protected_tests.append(common)

    profile = ProjectProfile(
        project=ProjectInfo(
            name=project_root.name,
            description=f"Auto-detected profile for {project_root.name}",
            type=project_type,
            languages=languages,
            frameworks=frameworks,
            default_language="ja",
            has_ui=has_ui,
            has_database=has_db,
            has_api=has_api,
        ),
        paths=ProjectPathsConfig(
            source_roots=source_roots,
            test_roots=test_roots,
            specs_dir=specs_dir,
            changes_dir=changes_dir,
            contracts_dir=contracts_dir,
        ),
        commands=ProjectCommandsConfig(
            test=test_cmd,
            test_results_format=test_format,  # type: ignore[arg-type]
            test_results_path=test_results_path,
            build=build_cmd,
            static_analysis=static_cmd,
        ),
        protected_paths=ProtectedPathsConfig(
            specs=protected_specs,
            contracts=protected_contracts,
            tests=protected_tests,
            gates_and_runners=protected_gates,
        ),
        acceptance=AcceptanceConfig(methods=methods),
        adapters=AdaptersConfig(optional_tech_adapters=optional_adapters),
    )

    confidence = "high" if signals and not uncertain else ("medium" if signals else "low")
    return DetectionReport(
        profile=profile,
        detected_signals=signals,
        uncertain_items=uncertain,
        confidence=confidence,
    )
