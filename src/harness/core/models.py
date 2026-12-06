"""技術非依存の共通 Pydantic v2 データモデル定義。

@file src/harness/core/models.py
@description プロジェクトプロファイル、モデル設定、正式仕様メタデータ、一括承認記録、
    品質ゲート判定、技術アダプター実行結果、独立レビュー判定、AI検収記録、
    実測メトリクスの構造化スキーマを定義する。

Why:
    特定の言語・フレームワークに依存しない Core を維持しながら、AI の自己申告に頼らず
    すべての工程・承認・検証結果を厳密な契約（スキーマ）で機械検証可能にするため。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

# === プロジェクトプロファイル設定モデル ===

ProjectType = Literal[
    "cli",
    "library",
    "web_app",
    "api_server",
    "desktop_app",
    "game",
    "monorepo",
    "other",
]
TestResultsFormat = Literal["junit_xml", "nunit_xml", "json", "exit_code"]
AcceptanceMethod = Literal["cli", "api", "web_browser", "gui_app", "game", "manual"]
AgentToolName = Literal["antigravity", "codex", "cursor"]


class ProjectInfo(BaseModel):
    """対象プロジェクトの基本属性。"""

    name: str = Field(..., min_length=1)
    description: str = ""
    type: ProjectType = "other"
    languages: list[str] = Field(default_factory=lambda: ["generic"], min_length=1)
    frameworks: list[str] = Field(default_factory=list)
    default_language: str = "ja"
    has_ui: bool = False
    has_database: bool = False
    has_api: bool = False


class ProjectPathsConfig(BaseModel):
    """プロジェクト内の主要ディレクトリ配置設定。"""

    source_roots: list[str] = Field(default_factory=lambda: ["src"])
    test_roots: list[str] = Field(default_factory=lambda: ["tests"])
    specs_dir: str = "openspec/specs"
    changes_dir: str = "openspec/changes"
    screens_dir: str = "docs/screens"
    contracts_dir: str = "contracts"
    artifacts_dir: str = "artifacts"


class ProjectCommandsConfig(BaseModel):
    """技術アダプターが実行する外部コマンド定義（引数配列形式、シェル解釈なし）。"""

    test: list[str] = Field(default_factory=list)
    test_results_format: TestResultsFormat = "exit_code"
    test_results_path: str | None = None
    build: list[str] = Field(default_factory=list)
    static_analysis: list[str] = Field(default_factory=list)
    app_launch: list[str] = Field(default_factory=list)
    db_verify: list[str] = Field(default_factory=list)
    schema_inspect: list[str] = Field(default_factory=list)
    screenshot_capture: list[str] = Field(default_factory=list)
    code_quality: list[str] = Field(default_factory=list)


class ProjectTimeoutsConfig(BaseModel):
    """コマンド実行タイムアウト設定（秒）。"""

    test_seconds: int = Field(default=300, ge=5, le=3600)
    build_seconds: int = Field(default=300, ge=5, le=3600)
    command_seconds: int = Field(default=120, ge=5, le=3600)


class ProtectedPathsConfig(BaseModel):
    """事前一括承認の対象とする保護パスと、再生成除外パスの定義。"""

    specs: list[str] = Field(
        default_factory=lambda: [
            "openspec/specs/**",
            "docs/screens/*.md",
            "docs/overview/**",
        ]
    )
    contracts: list[str] = Field(
        default_factory=lambda: [
            "contracts/**",
            "**/openapi*.yaml",
            "**/openapi*.yml",
            "**/openapi*.json",
            "db/migrations/**",
            "**/*.sql",
        ]
    )
    tests: list[str] = Field(
        default_factory=lambda: [
            "tests/**",
            "test/**",
            "__tests__/**",
            "**/*.test.*",
            "**/*.spec.*",
        ]
    )
    screenshots: list[str] = Field(
        default_factory=lambda: [
            "docs/screens/assets/**",
            "**/__snapshots__/**",
        ]
    )
    gates_and_runners: list[str] = Field(
        default_factory=lambda: [
            "harness.yaml",
            ".harness/profile.yaml",
            ".harness/config/**/*.yaml",
            ".harness/config/**/*.yml",
            "openspec/config.yaml",
            "mkdocs.yml",
        ]
    )
    guard_system: list[str] = Field(
        default_factory=lambda: [
            "AGENTS.md",
            ".agents/rules/**",
            ".agents/skills/**",
            ".harness/rules/**",
            ".harness/agents/**",
            ".harness/workflows/**",
            ".harness/templates/**",
            ".githooks/**",
            ".github/CODEOWNERS",
            ".github/workflows/**",
        ]
    )
    generated_excluded: list[str] = Field(
        default_factory=lambda: [
            "artifacts/**",
            "site/**",
            ".cursor/rules/**",
            ".cursor/skills/**",
            ".harness/config/skills-index.json",
            ".harness/config/integrity-manifest.sha256",
            "recovery/code-graph.json",
            "**/__pycache__/**",
            "**/*.pyc",
            "**/*.pyo",
            ".pytest_cache/**",
        ]
    )


class QualityGatesPolicy(BaseModel):
    """機械的品質ゲートのフェイルクローズ条件。"""

    fail_on_zero_tests: bool = True
    fail_on_missing_test_results: bool = True
    fail_on_unverified_specs_in_strict: bool = True
    fail_on_missing_evidence_citation: bool = True
    fail_on_sample_in_official_specs: bool = True
    fail_on_sync_drift: bool = True
    fail_on_integrity_mismatch: bool = True
    require_independent_reviewer: bool = True
    require_signed_attestation: bool = False
    require_openspec_cli: bool = False
    max_repair_cycles: int = Field(default=3, ge=1, le=10)
    max_same_issue_repairs: int = Field(default=2, ge=1, le=5)
    evidence_max_age_hours: int = Field(default=24, ge=1, le=168)


class ApprovalGuardPolicy(BaseModel):
    """仕様・テスト・正式画像変更承認ガードの設定。"""

    enabled: bool = True
    require_batch_approval: bool = True
    approval_record_filename: str = "approval.json"
    forbid_self_approval: bool = True
    forbidden_approver_names: list[str] = Field(
        default_factory=lambda: [
            "ai",
            "agent",
            "subagent",
            "assistant",
            "antigravity",
            "codex",
            "cursor",
            "claude",
            "gemini",
            "gpt",
            "self",
            "bot",
            "auto",
        ]
    )
    require_git_user_name: bool = True
    require_spec_attribution_on_modify: bool = True
    require_signed_approval: bool = False
    require_authentic_approval_in_ci: bool = False


class SafetyPolicy(BaseModel):
    """危険操作・ネットワーク・実行環境の安全性制御設定。"""

    allow_network: bool = False
    allowed_commands: list[str] = Field(default_factory=list)
    forbidden_command_patterns: list[str] = Field(default_factory=list)
    forbid_desktop_input_takeover: bool = True
    forbid_production_db_access: bool = True


def _default_acceptance_methods() -> list[AcceptanceMethod]:
    return ["cli"]


def _default_agent_tools() -> list[AgentToolName]:
    return ["antigravity", "codex", "cursor"]


def _default_tier_mapping() -> dict[ModelTier, str]:
    return {
        "high": "tool_default",
        "default": "tool_default",
        "medium": "tool_default",
        "light": "tool_default",
    }


class AcceptanceConfig(BaseModel):
    """AI検収で利用可能な操作手段の設定。"""

    methods: list[AcceptanceMethod] = Field(default_factory=_default_acceptance_methods)


class ExternalOssConfig(BaseModel):
    """利用する外部OSS連携の有効/無効設定。"""

    openspec: bool = True
    superpowers: bool = True
    specship: bool = True
    reverse_spec_flow: bool = True
    gstack: bool = False
    mkdocs_material: bool = True


class AdaptersConfig(BaseModel):
    """AIツールアダプターおよび任意技術アダプター設定。"""

    agent_tools: list[AgentToolName] = Field(default_factory=_default_agent_tools)
    optional_tech_adapters: list[str] = Field(default_factory=list)


class PullRequestPolicy(BaseModel):
    """大規模変更レビュー目安。"""

    review_above_files: int = Field(default=20, ge=1)
    review_above_lines: int = Field(default=500, ge=1)


class ProjectProfile(BaseModel):
    """プロジェクトごとの技術スタック・検証・保護設定の正本（`harness.yaml`）。"""

    schema_version: Literal[1] = 1
    project: ProjectInfo = Field(default_factory=lambda: ProjectInfo(name="unnamed-project"))
    paths: ProjectPathsConfig = Field(default_factory=ProjectPathsConfig)
    commands: ProjectCommandsConfig = Field(default_factory=ProjectCommandsConfig)
    timeouts: ProjectTimeoutsConfig = Field(default_factory=ProjectTimeoutsConfig)
    protected_paths: ProtectedPathsConfig = Field(default_factory=ProtectedPathsConfig)
    gates: QualityGatesPolicy = Field(default_factory=QualityGatesPolicy)
    approval_guard: ApprovalGuardPolicy = Field(default_factory=ApprovalGuardPolicy)
    safety: SafetyPolicy = Field(default_factory=SafetyPolicy)
    acceptance: AcceptanceConfig = Field(default_factory=AcceptanceConfig)
    external_oss: ExternalOssConfig = Field(default_factory=ExternalOssConfig)
    adapters: AdaptersConfig = Field(default_factory=AdaptersConfig)
    pr_guard: PullRequestPolicy = Field(default_factory=PullRequestPolicy)


# === モデル設定モデル ===

ModelTier = Literal["high", "default", "medium", "light"]


class ToolModelMapping(BaseModel):
    """AIツール別のモデル階層マッピング（未確認モデルIDは初期設定に含めない）。"""

    verification_status: str = "tool_default_only"
    tier_mapping: dict[ModelTier, str] = Field(default_factory=_default_tier_mapping)
    notes: str = ""


class RoleModelAssignment(BaseModel):
    """論理役割ごとのモデル階層・任意上書き・フォールバック設定。"""

    tier: ModelTier = "default"
    purpose: str = ""
    model_override: str | None = None
    fallback_tier: ModelTier = "default"


class ModelsConfig(BaseModel):
    """モデル設定の一元管理スキーマ（個人設定やAPIキーは含めない）。"""

    schema_version: Literal[1] = 1
    default_tool: Literal["antigravity", "codex", "cursor", "generic"] = "generic"
    fallback_policy: dict[str, Any] = Field(
        default_factory=lambda: {
            "when_unset": "tool_default",
            "order": ["role_override", "tier_mapping", "tool_default"],
        }
    )
    tools: dict[str, ToolModelMapping] = Field(default_factory=dict)
    roles: dict[str, RoleModelAssignment] = Field(default_factory=dict)


# === エージェント役割・外部OSS台帳モデル ===


class AgentRoleConfig(BaseModel):
    """論理エージェント役割定義（`agents/*.yaml`）。"""

    id: str
    name: str
    role_summary: str
    model_tier: ModelTier
    activation_conditions: list[str] = Field(default_factory=list)
    auto_activate: bool = True
    subagent_capable: bool = False
    responsibilities: list[str] = Field(..., min_length=1)
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    readable_paths: list[str] = Field(default_factory=list)
    editable_paths: list[str] = Field(default_factory=list)
    forbidden_actions: list[str] = Field(default_factory=list)
    forbidden_paths: list[str] = Field(default_factory=list)
    required_rules: list[str] = Field(default_factory=list)
    recommended_skills: list[str] = Field(default_factory=list)
    completion_criteria: list[str] = Field(..., min_length=1)


class ExternalSourceRecord(BaseModel):
    """外部OSS連携の来歴・ライセンス・依存区分記録。"""

    id: str
    name: str
    repository: str
    version: str
    commit: str
    license: str
    dependency_type: Literal["required", "optional", "reference_only"]
    distribution_mode: Literal["external_dependency", "vendored_mit", "ported_logic", "not_installed"]
    install_method: str
    local_paths: list[str] = Field(default_factory=list)
    status: str
    notes: str = ""


class ExternalSourcesManifest(BaseModel):
    """外部OSS統合マニフェストスキーマ。"""

    schema_version: Literal[1] = 1
    sources: list[ExternalSourceRecord] = Field(default_factory=list)


# === 正式仕様・トレーサビリティモデル ===

SpecStatus = Literal[
    "draft",
    "observed_from_code",
    "pending_confirmation",
    "approved",
    "deprecated",
]


class SpecFrontmatter(BaseModel):
    """正式機能仕様書（チェック仕様・DB/API統合仕様）の YAML frontmatter スキーマ。"""

    feature_id: str = Field(..., min_length=3)
    spec_id: str = Field(..., min_length=3)
    title: str = Field(..., min_length=1)
    status: SpecStatus
    owner: str = Field(default="未割当")
    evidence: list[str] = Field(default_factory=list)
    tests: list[str] = Field(default_factory=list)
    related_specs: list[str] = Field(default_factory=list)
    screens: list[str] = Field(default_factory=list)
    data_models: list[str] = Field(default_factory=list)
    api_contracts: list[str] = Field(default_factory=list)
    external_integrations: list[str] = Field(default_factory=list)
    related_issues: list[str] = Field(default_factory=list)
    is_sample: bool = Field(default=False)
    last_modified_by: str | None = None
    last_modified_at: str | None = None
    approved_by: str | None = None
    approval_ref: str | None = None
    modified_by_tool: str | None = None
    last_change_id: str | None = None

    @field_validator("last_modified_at", mode="before")
    @classmethod
    def coerce_yaml_datetime(cls, value: object) -> str | None:
        """YAML safe_load が datetime/date へ自動変換した値を ISO 文字列へ戻す。"""
        if value is None:
            return None
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        return str(value)


class SpecValidationIssue(BaseModel):
    """仕様検証で検出された個別の違反または警告。"""

    file_path: str
    severity: Literal["error", "warning"]
    code: str
    message: str


class SpecCheckReport(BaseModel):
    """仕様整合性検証全体の集計結果。"""

    checked_files: int
    valid_specs: int
    unknown_count: int
    openspec_cli_status: Literal["passed", "failed", "skipped", "not_installed"] = "skipped"
    openspec_cli_message: str = ""
    issues: list[SpecValidationIssue] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        """エラー 0 件かつ OpenSpec CLI が失敗していない場合のみ True。"""
        has_errors = any(item.severity == "error" for item in self.issues)
        return self.openspec_cli_status != "failed" and not has_errors


# === 一括承認ガードモデル ===


class ApprovalSpecChange(BaseModel):
    """承認対象の仕様変更項目。"""

    spec_id: str = Field(..., min_length=1)
    path: str = Field(..., min_length=1)
    operation: Literal["add", "modify", "delete", "rename"] = "modify"
    before_summary: str = ""
    after_summary: str = ""
    summary: str = ""
    reason: str = ""
    impact_scope: str = ""
    preserved_specs: list[str] = Field(default_factory=list)
    target_check_ids: list[str] = Field(default_factory=list)
    target_sections: list[str] = Field(default_factory=list)


class ApprovalTestChange(BaseModel):
    """承認対象のテスト変更項目。"""

    test_id: str = Field(..., min_length=1)
    spec_id: str = Field(..., min_length=1)
    path: str = Field(..., min_length=1)
    operation: Literal["add", "modify", "delete", "rename"] = "modify"
    test_type: str = ""
    purpose: str = ""
    before_condition: str = ""
    before_expectation: str = ""
    after_condition: str = ""
    after_expectation: str = ""
    reason: str = ""
    lost_verification_capability: str = ""
    replacement_test: str = ""
    regression_risk: str = ""


class ApprovalScreenshotChange(BaseModel):
    """承認対象の正式スクリーンショット更新項目。"""

    screen_id: str = Field(..., min_length=1)
    path: str = Field(..., min_length=1)
    state: str = "default"
    expected_change: str = ""


class ApprovalAttribution(BaseModel):
    """変更担当者および記録日時（個人情報・端末名・メールアドレスは自動収集しない）。

    Why:
        要件24「端末名、ユーザー名、メールアドレスなどの不要な個人情報を自動収集・公開しない」に従い、
        Git の `user.name`（本人認証の証明ではないことを明記）と日時・ツール名・依頼概要のみを記録する。
    """

    git_user_name: str = Field(..., min_length=1)
    ai_tool: str = Field(..., min_length=1)
    recorded_at: str = Field(..., min_length=1)
    issue_or_request: str = ""
    identity_disclaimer: str = "git_user_name_is_not_cryptographic_identity"


class ApprovalRevision(BaseModel):
    """追加承認・部分承認の履歴エントリ。"""

    revision: int
    approver: str
    approval_source: str
    approved_at: str
    added_paths: list[str] = Field(default_factory=list)
    note: str = ""
    scope_hash: str = ""


class ApprovalRecord(BaseModel):
    """変更単位の事前一括承認記録（`openspec/changes/<change-id>/approval.json`）。"""

    schema_version: Literal[1] = 1
    change_id: str = Field(..., min_length=1)
    status: Literal["pending_approval", "approved", "partially_approved", "rejected"] = "pending_approval"
    base_commit: str | None = None
    dirty_files_at_start: list[str] = Field(default_factory=list)
    protected_baseline_hashes: dict[str, str] = Field(default_factory=dict)
    attribution: ApprovalAttribution
    spec_changes: list[ApprovalSpecChange] = Field(default_factory=list)
    test_changes: list[ApprovalTestChange] = Field(default_factory=list)
    screenshot_changes: list[ApprovalScreenshotChange] = Field(default_factory=list)
    allowed_extra_paths: list[str] = Field(default_factory=list)
    approved_paths: list[str] = Field(default_factory=list)
    rejected_paths: list[str] = Field(default_factory=list)
    proposal_hash: str = ""
    scope_hash: str = ""
    approval_digest: str = ""
    approver: str | None = None
    approval_source: str | None = None
    approved_at: str | None = None
    approval_note: str = ""
    signer: str | None = None
    authenticity_level: Literal["unverified_local_claim", "ssh_signature_verified", "trusted_ci_verified"] = (
        "unverified_local_claim"
    )
    authenticity_note: str = "content_hash_only_not_human_identity_proof"
    revisions: list[ApprovalRevision] = Field(default_factory=list)
    change_reason: str = ""
    affected_spec_ids: list[str] = Field(default_factory=list)
    affected_tests: list[str] = Field(default_factory=list)
    related_issue_or_pr: str = ""


# === 技術アダプター・品質ゲート・ワークフローモデル ===

GateStatus = Literal["PASS", "FAIL", "BLOCKED", "NOT_APPLICABLE", "NOT_RUN"]
WorkflowRoute = Literal["fast", "standard", "strict", "recovery", "refactor"]
SpecShipPhase = Literal["recon", "plan", "approval", "build", "validate", "recover", "ship", "resume"]


class AdapterResult(BaseModel):
    """全技術アダプターが返す共通実行結果スキーマ（要件28）。"""

    adapter_type: str
    adapter_name: str
    status: GateStatus
    exit_code: int = 0
    duration_seconds: float = 0.0
    total_count: int = 0
    passed_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    log_path: str | None = None
    evidence_paths: list[str] = Field(default_factory=list)
    not_run_reason: str = ""
    error_message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class GateResult(BaseModel):
    """個別品質ゲートの検証結果。"""

    guard: str
    target: str
    baseline_commit: str | None
    status: GateStatus
    violation: str = ""
    evidence: dict[str, str] = Field(default_factory=dict)
    action: str = ""
    executed_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    detail: str = ""


class ValidationVerdict(BaseModel):
    """独立レビュアーの構造化判定（SpecShip 準拠・自己承認禁止）。"""

    change_id: str
    workflow: WorkflowRoute
    reviewer_id: str = Field(..., min_length=1)
    developer_id: str = Field(..., min_length=1)
    verdict: Literal["PASS", "FAIL", "SKIPPED"]
    checked_at: str
    evidence_paths: list[str] = Field(default_factory=list)
    blocking_issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    summary: str = ""
    test_semantics_reviewed: bool | None = None
    test_semantics_note: str = ""
    spec_sync_decision: Literal["updated", "no_spec_change_justified", "not_applicable"] | None = None
    spec_sync_note: str = ""

    @field_validator("reviewer_id")
    @classmethod
    def reviewer_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("reviewer_id must not be empty")
        return stripped


class AcceptanceCheckRecord(BaseModel):
    """受け入れ条件ごとの AI 検収記録（要件22）。"""

    spec_id: str
    check_id: str = ""
    steps: str
    expected: str
    actual: str
    status: Literal["PASS", "FAIL", "BLOCKED", "NOT_RUN"]
    evidence_paths: list[str] = Field(default_factory=list)
    residual_risk: str = ""


class AcceptanceReport(BaseModel):
    """Acceptance Agent による検収レポート構造化モデル。"""

    change_id: str
    acceptance_agent_id: str
    developer_id: str
    method: AcceptanceMethod = "cli"
    executed_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    items: list[AcceptanceCheckRecord] = Field(default_factory=list)
    overall_status: Literal["PASS", "FAIL", "BLOCKED", "NOT_RUN"] = "NOT_RUN"
    summary: str = ""


class PhaseGateState(BaseModel):
    """SpecShip 統合ワークフローのフェーズ状態・修復回数管理モデル。"""

    change_id: str
    workflow: WorkflowRoute = "standard"
    current_phase: SpecShipPhase = "plan"
    completed_phases: list[SpecShipPhase] = Field(default_factory=list)
    base_commit: str | None = None
    repair_attempts: int = Field(default=0, ge=0)
    max_repair_cycles: int = Field(default=3, ge=1)
    same_issue_attempts: dict[str, int] = Field(default_factory=dict)
    max_same_issue_repairs: int = Field(default=2, ge=1)
    tasks_completed: bool = False
    build_green: bool = False
    last_failure_reason: str | None = None
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


# === 実測メトリクス・比較実験ログモデル ===


class TokenUsageRecord(BaseModel):
    """トークン消費記録（取得不能時は推定せず unavailable を維持する）。"""

    status: Literal["recorded", "unavailable"] = "unavailable"
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    note: str = "取得不可のため未記録（推定値なし）"


class ExperimentRunRecord(BaseModel):
    """実務向けの性能・運用評価ログ。"""

    run_id: str
    experiment_mode: Literal["no_skills", "sdd_only", "tdd_only", "full_harness"] = "full_harness"
    task_summary: str
    workflow: WorkflowRoute = "standard"
    started_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    finished_at: str | None = None
    skills_used: list[str] = Field(default_factory=list)
    models_used: list[str] = Field(default_factory=list)
    subagents_invoked: list[str] = Field(default_factory=list)
    human_confirmations: int = Field(default=0, ge=0)
    unnecessary_stops: int = Field(default=0, ge=0)
    review_findings_count: int = Field(default=0, ge=0)
    repair_attempts: int = Field(default=0, ge=0)
    spec_changes_count: int = 0
    modified_files: list[str] = Field(default_factory=list)
    unresolved_items: list[str] = Field(default_factory=list)
    timings_seconds: dict[str, float] = Field(default_factory=dict)
    token_usage: TokenUsageRecord = Field(default_factory=TokenUsageRecord)
