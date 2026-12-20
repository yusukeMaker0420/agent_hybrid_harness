"""5ルート開発ルーター & 動的コンテキスト選択エンジン（Progressive Disclosure）。

@file src/harness/workflow/router.py
@description 自然言語の開発依頼・対象パス・現在工程から、
    FAST / STANDARD / STRICT / RECOVERY / REFACTOR の5ルートを自動分類し、
    今回必要な Rules / Skills / Templates / Roles のみを決定的に選択する。

Why:
    要件8（コンテキスト最適化）と要件12（5ルート開発ルーター）を満たし、
    毎回全スキルや全仕様を読み込む無駄を省きつつ、どのルートでも
    仕様・テスト変更承認と危険操作禁止を絶対に省略させないため。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.approval.guard import classify_protected_path
from harness.core.config import (
    harness_package_root,
    load_project_profile,
    load_workflows,
    load_yaml_file,
)
from harness.core.models import WorkflowRoute
from harness.core.paths import normalize_rel_path


@dataclass
class ContextRouteResult:
    """動的ルーティングの解決結果。"""

    workflow: WorkflowRoute
    matched_domains: list[str]
    always_load: list[str]
    rules: list[str]
    skills: list[str]
    templates: list[str]
    roles: list[str]
    protected_paths: list[str] = field(default_factory=list)
    approval_instruction: str = ""
    loaded_files: list[str] = field(default_factory=list)
    total_chars: int = 0
    total_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "workflow": self.workflow,
            "matched_domains": self.matched_domains,
            "always_load": self.always_load,
            "rules": self.rules,
            "skills": self.skills,
            "templates": self.templates,
            "roles": self.roles,
            "protected_paths": self.protected_paths,
            "approval_instruction": self.approval_instruction,
            "loaded_files": self.loaded_files,
            "total_chars": self.total_chars,
            "total_bytes": self.total_bytes,
        }


def _matches_any_path(target_paths: list[str], patterns: list[str]) -> bool:
    for raw_target in target_paths:
        target = normalize_rel_path(raw_target)
        for raw_pat in patterns:
            pat = normalize_rel_path(raw_pat).rstrip("*")
            if not pat:
                continue
            if pat.endswith("/"):
                if target.startswith(pat):
                    return True
            elif pat in target or target.startswith(pat):
                return True
    return False


def classify_workflow(
    repo_root: Path,
    prompt: str,
    *,
    paths: list[str] | None = None,
    explicit_workflow: str | None = None,
) -> WorkflowRoute:
    """依頼内容・対象パスから FAST / STANDARD / STRICT / RECOVERY / REFACTOR を自動分類する。"""
    valid_routes: set[str] = {"fast", "standard", "strict", "recovery", "refactor"}
    if explicit_workflow:
        wf = explicit_workflow.strip().lower()
        if wf in valid_routes:
            return wf  # type: ignore[return-value]
        raise ValueError(f"未対応のワークフロー指定です: {explicit_workflow}")

    workflows = load_workflows(repo_root)
    routing = workflows.get("routing", {})
    rules = routing.get("classification_rules", {})
    lower_prompt = prompt.lower()
    norm_paths = [normalize_rel_path(p) for p in (paths or [])]

    # 1. RECOVERY（仕様復元・レガシー比較・移植漏れ調査）
    rec_cfg = rules.get("recovery", {})
    rec_kw = [str(k).lower() for k in rec_cfg.get("trigger_keywords", ["仕様復元", "逆抽出", "reverse-spec", "移植漏れ", "旧新比較", "recovery"])]
    if any(kw in lower_prompt for kw in rec_kw):
        return "recovery"

    # 2. REFACTOR（振る舞い維持の内部構造改善）
    ref_cfg = rules.get("refactor", {})
    ref_kw = [str(k).lower() for k in ref_cfg.get("trigger_keywords", ["リファクタ", "refactor", "技術的負債", "構造改善", "責務分離"])]
    # バグ修正や機能追加と混在しない場合のみ REFACTOR（要件26: バグ修正と混在させない）
    behavior_change_markers = ["機能追加", "仕様変更", "バグ修正", "bugfix", "新機能"]
    if any(kw in lower_prompt for kw in ref_kw) and not any(m in lower_prompt for m in behavior_change_markers):
        return "refactor"

    # 3. STRICT（認証・権限・DB・移行・外部連携・大規模変更）
    strict_cfg = rules.get("strict", {})
    strict_kw = [
        str(k).lower()
        for k in strict_cfg.get(
            "trigger_keywords",
            ["認証", "認可", "権限", "テナント", "db", "データベース", "マイグレーション", "データ移行", "外部連携", "破壊的", "スキーマ", "トランザクション"],
        )
    ]
    profile = load_project_profile(repo_root)
    contracts_prefix = normalize_rel_path(profile.paths.contracts_dir).rstrip("/") + "/"
    strict_paths = [
        str(p) for p in strict_cfg.get("trigger_paths", ["docs/contracts/", "db/migrations/", "db/", ".github/"])
    ]
    if contracts_prefix not in strict_paths:
        strict_paths.append(contracts_prefix)
    if any(kw in lower_prompt for kw in strict_kw) or _matches_any_path(norm_paths, strict_paths):
        return "strict"

    # 4. FAST（低リスクな文言・タイポ・軽微修正）
    fast_cfg = rules.get("fast", {})
    fast_kw = [str(k).lower() for k in fast_cfg.get("trigger_keywords", ["文言", "タイポ", "typo", "コメント修正", "表記修正", "余白", "ラベル"])]
    max_files = int(fast_cfg.get("max_estimated_files", 2))
    logic_markers = ["バグ", "bug", "仕様変更", "テスト", "ロジック", "計算", "api", "db", "権限"]
    if (
        not any(m in lower_prompt for m in logic_markers)
        and len(norm_paths) <= max_files
        and any(kw in lower_prompt for kw in fast_kw)
    ):
        return "fast"

    default_wf = str(routing.get("default_workflow", "standard"))
    return default_wf if default_wf in valid_routes else "standard"  # type: ignore[return-value]


def _load_context_routing_cfg(repo_root: Path) -> dict[str, Any]:
    for path in (
        repo_root / ".harness" / "config" / "context-routing.yaml",
        harness_package_root() / "profiles" / "context-routing.default.yaml",
    ):
        if path.is_file():
            return load_yaml_file(path)
    return {"always_load": ["AGENTS.md"], "domains": {}}


def resolve_context_route(
    repo_root: Path,
    prompt: str,
    *,
    paths: list[str] | None = None,
    stage: str | None = None,
    explicit_workflow: str | None = None,
) -> ContextRouteResult:
    """依頼文・変更対象パス・現在工程から今回読み込む最小限のファイル群を決定する。"""
    cfg = _load_context_routing_cfg(repo_root)
    workflows = load_workflows(repo_root)
    wf_name = classify_workflow(repo_root, prompt, paths=paths, explicit_workflow=explicit_workflow)
    wf_def = workflows.get(wf_name, {})

    lower_prompt = prompt.lower()
    norm_paths = [normalize_rel_path(p) for p in (paths or [])]
    domains_cfg: dict[str, Any] = cfg.get("domains", {})

    matched_domains: list[str] = []
    selected_rules: list[str] = []
    selected_skills: list[str] = ["development-router"]
    selected_templates: list[str] = []
    selected_roles: list[str] = []

    def _add(bucket: list[str], item: str) -> None:
        if item and item not in bucket:
            bucket.append(item)

    # ワークフロー定義のステージから必要な役割・スキルを抽出
    stages = wf_def.get("stages", [])
    for idx, st in enumerate(stages):
        if stage and st.get("id") != stage:
            continue
        if stage or idx == 0:
            if st.get("role"):
                _add(selected_roles, str(st["role"]))
            for sk in st.get("skills", []):
                _add(selected_skills, str(sk))

    # RECOVERY / REFACTOR 特別プロファイル適用
    special_profiles = cfg.get("special_profiles", {})
    if wf_name in special_profiles:
        prof = special_profiles[wf_name]
        _add(matched_domains, f"route:{wf_name}")
        for r in prof.get("rules", []):
            _add(selected_rules, str(r))
        for sk in prof.get("skills", []):
            _add(selected_skills, str(sk))
        for tp in prof.get("templates", []):
            _add(selected_templates, str(tp))
        for rl in prof.get("roles", []):
            _add(selected_roles, str(rl))

    # ドメイン別キーワード・パス・ステージ判定
    for dom_name, dom in domains_cfg.items():
        kws = [str(k).lower() for k in dom.get("trigger_keywords", [])]
        tpaths = [str(p) for p in dom.get("trigger_paths", [])]
        tstages = [str(s) for s in dom.get("trigger_stages", [])]
        if (
            any(kw in lower_prompt for kw in kws)
            or _matches_any_path(norm_paths, tpaths)
            or (stage is not None and stage in tstages)
        ):
            _add(matched_domains, dom_name)
            _add(selected_rules, str(dom.get("rule", "")))
            for sk in dom.get("skills", []):
                _add(selected_skills, str(sk))
            for tp in dom.get("templates", []):
                _add(selected_templates, str(tp))

    if not selected_rules and "development" in domains_cfg:
        _add(matched_domains, "development")
        _add(selected_rules, str(domains_cfg["development"].get("rule", "")))

    profile = load_project_profile(repo_root)
    protected = [p for p in norm_paths if classify_protected_path(p, profile) not in (None, "generated")]
    instruction = ""
    if protected or stage == "batch_approval" or any(
        word in lower_prompt for word in ("テスト", "仕様", "契約", "test", "spec", "tdd", "回帰", "スクリーンショット")
    ):
        _add(selected_skills, "change-approval-batch")
        _add(selected_rules, ".harness/rules/pr-change-management.md")
        _add(selected_templates, ".harness/templates/batch-approval-request.md")
        instruction = (
            "保護対象を変更する場合は編集前に guarded-harness approval snapshot --change-id <ID> "
            "--proposal-json <提案JSON> で保存し、変更前後と理由をユーザーに提示して明示承認を待つ。"
            "承認を記録後、対象ファイルを実際に編集し、guarded-harness approval check "
            "--change-id <ID> --require-applied で差分を確認する。"
        )

    # 依存ルールの推移的解決
    rule_to_dom = {str(d.get("rule", "")): name for name, d in domains_cfg.items()}
    queue = list(selected_rules)
    while queue:
        cur = queue.pop(0)
        dom_name_opt = rule_to_dom.get(cur)
        if not dom_name_opt:
            continue
        for dep in domains_cfg[dom_name_opt].get("depends_on_rules", []):
            dep_cfg = domains_cfg.get(dep)
            if dep_cfg:
                dep_rule = str(dep_cfg.get("rule", ""))
                if dep_rule and dep_rule not in selected_rules:
                    selected_rules.append(dep_rule)
                    queue.append(dep_rule)

    # FAST かつ保護対象を含まない場合は重量テンプレートを抑止
    profile = load_project_profile(repo_root)
    protected_prefixes = [
        normalize_rel_path(profile.paths.specs_dir).rstrip("/") + "/",
        normalize_rel_path(profile.paths.changes_dir).rstrip("/") + "/",
        normalize_rel_path(profile.paths.screens_dir).rstrip("/") + "/",
        normalize_rel_path(profile.paths.contracts_dir).rstrip("/") + "/",
        "tests/",
    ]
    if wf_name == "fast" and not _matches_any_path(norm_paths, protected_prefixes):
        selected_templates = [t for t in selected_templates if "feature-spec" not in t]

    always_load = [str(p) for p in cfg.get("always_load", ["AGENTS.md"])]
    skill_paths = [
        f".agents/skills/{sk}/SKILL.md"
        if (repo_root / ".agents" / "skills" / sk / "SKILL.md").is_file()
        else f"skills/{sk}/SKILL.md"
        for sk in selected_skills
    ]

    loaded_files: list[str] = []
    for rel in [*always_load, *selected_rules, *skill_paths, *selected_templates]:
        if rel and (repo_root / rel).is_file() and rel not in loaded_files:
            loaded_files.append(rel)

    total_chars = 0
    total_bytes = 0
    for rel in loaded_files:
        raw = (repo_root / rel).read_bytes()
        total_bytes += len(raw)
        total_chars += len(raw.decode("utf-8", errors="replace"))

    return ContextRouteResult(
        workflow=wf_name,
        matched_domains=matched_domains,
        always_load=always_load,
        rules=selected_rules,
        skills=selected_skills,
        templates=selected_templates,
        roles=selected_roles,
        protected_paths=protected,
        approval_instruction=instruction,
        loaded_files=loaded_files,
        total_chars=total_chars,
        total_bytes=total_bytes,
    )
