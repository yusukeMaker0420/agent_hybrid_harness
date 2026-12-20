"""guarded-ai-dev-harness 共通 CLI モジュール（要件31）。

@file src/harness/cli/main.py
@description 導入（init）、技術スタック検出（detect）、環境診断（doctor）、初期化（setup）、
    AIツール同期（sync）、更新（update）、撤去（uninstall）、開発ルーター（route）、
    開発状態確認（status）、承認管理（approval / guard）、品質ゲート（validate）、
    テスト実行（test）、仕様検証（spec-check）、トレーサビリティ（trace）、
    仕様ポータル生成・閲覧（docs-build / docs-serve）、レポート生成（report / review-diff）、
    中断再開（resume）、フェーズゲート（phase-gate）、メトリクス記録（metrics）を提供する。

Why:
    CLI で機械実行できる検証・承認・導入・同期を単一の入口に集約し、
    必須ゲート違反時は必ず非ゼロ終了コードを返すことで AI の自己申告に依存しない運用を実現するため。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Literal

import typer
from rich.console import Console
from rich.table import Table

from harness import HARNESS_NAME, __version__
from harness.adapters.agent_tools import TOOL_CAPABILITY_MATRIX, sync_all_tools
from harness.adapters.command import GenericCommandTestRunner
from harness.approval.guard import check_protected_changes
from harness.approval.manager import (
    approval_file_path,
    record_additional_approval,
    record_approval,
    snapshot_baseline,
)
from harness.core.config import (
    find_project_root,
    load_agent_roles,
    load_external_sources,
    load_models_config,
    load_project_profile,
    load_workflows,
    resolve_profile_path,
    resolve_role_model,
)
from harness.core.git_ops import collect_git_attribution, get_head_commit, is_git_repo
from harness.core.models import (
    ApprovalRecord,
    ApprovalScreenshotChange,
    ApprovalSpecChange,
    ApprovalTestChange,
    WorkflowPhase,
    WorkflowRoute,
)
from harness.core.paths import normalize_rel_path
from harness.core.profile_detector import detect_project_profile
from harness.installation.installer import init_project, uninstall_project, update_project
from harness.reporting.metrics import finish_metric_run, list_metric_runs, start_metric_run
from harness.reporting.portal_builder import build_portal
from harness.reporting.quality_report import generate_quality_report
from harness.reporting.review_diff import generate_review_diff
from harness.validation.quality_gate import run_quality_gates
from harness.validation.reverse_spec import build_code_graph, next_spec_id
from harness.validation.spec_validator import check_specs
from harness.validation.traceability import compute_traceability
from harness.validation.visual_validator import (
    promote_approved_screenshots,
    run_visual_verification,
)
from harness.workflow.engine import (
    finish_workflow,
    inspect_resume_state,
    run_workflow_validation,
    start_workflow,
)
from harness.workflow.phase_gate import evaluate_phase_gate
from harness.workflow.router import resolve_context_route

app = typer.Typer(
    name="guarded-harness",
    help=f"{HARNESS_NAME} v{__version__} — ガード付き自律AI開発ハーネス CLI",
    no_args_is_help=True,
)
approval_app = typer.Typer(help="仕様・テスト・正式画像変更の一括承認管理と差分ガード検証")
visual_app = typer.Typer(help="スクリーンショット自動撮影・比較検証・正式画像昇格")
workflow_app = typer.Typer(help="変更ワークフローの開始・検証・完了判定")
metrics_app = typer.Typer(help="実測性能・運用評価メトリクスの記録と一覧")

app.add_typer(approval_app, name="approval")
app.add_typer(approval_app, name="guard")  # 参照元 CLI との互換エイリアス
app.add_typer(visual_app, name="visual")
app.add_typer(workflow_app, name="workflow")
app.add_typer(metrics_app, name="metrics")

console = Console()


# === 導入・検出・診断・更新・撤去 ===


@app.command()
def version() -> None:
    """ハーネスのバージョンを表示する。"""
    console.print(f"{HARNESS_NAME} {__version__}")


@app.command()
def detect(
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
    json_output: bool = typer.Option(False, "--json", help="JSON形式で出力する"),
) -> None:
    """既存プロジェクトの技術スタックを非破壊で自動検出しプロファイル候補を表示する。"""
    root = (path or Path.cwd()).resolve()
    rep = detect_project_profile(root)
    if json_output:
        typer.echo(
            json.dumps(
                {
                    "confidence": rep.confidence,
                    "detected_signals": rep.detected_signals,
                    "uncertain_items": rep.uncertain_items,
                    "profile": rep.profile.model_dump(mode="json"),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    console.print(f"[cyan]Project:[/cyan] {rep.profile.project.name} (type={rep.profile.project.type}, confidence={rep.confidence})")
    console.print(f"[cyan]Languages:[/cyan] {', '.join(rep.profile.project.languages)} | [cyan]Frameworks:[/cyan] {', '.join(rep.profile.project.frameworks) or '-'}")
    console.print(f"[cyan]Test Command:[/cyan] {' '.join(rep.profile.commands.test) or '(未検出)'}")
    if rep.detected_signals:
        console.print("[green]Detected signals:[/green]")
        for sig in rep.detected_signals:
            console.print(f"  - {sig}")
    if rep.uncertain_items:
        console.print("[yellow]要確認事項（推測で破壊的設定は行いません）:[/yellow]")
        for item in rep.uncertain_items:
            console.print(f"  - {item}")


@app.command()
def init(
    path: Path | None = typer.Option(None, "--path", help="導入先プロジェクトディレクトリ"),
    dry_run: bool = typer.Option(False, "--dry-run", help="変更予定のみ確認しファイルを書き込まない"),
    force_profile: bool = typer.Option(False, "--force-profile", help="既存の harness.yaml をバックアップして再生成する"),
) -> None:
    """既存または新規プロジェクトへハーネスを安全・冪等に導入する。"""
    root = (path or Path.cwd()).resolve()
    rep = init_project(root, dry_run=dry_run, force_profile=force_profile)
    mode = "DRY-RUN" if dry_run else "INIT COMPLETE"
    console.print(f"[green]=== {mode} ({rep.harness_version}) ===[/green]")
    console.print(f"  作成予定/完了: {len(rep.created_files)} 件 | 更新: {len(rep.updated_files)} 件 | 維持: {len(rep.preserved_files)} 件")
    if rep.conflicts:
        console.print("[yellow]検出された競合・既存設定:[/yellow]")
        for item in rep.conflicts:
            console.print(f"  - {item}")
    if rep.backup_dir:
        console.print(f"  バックアップ保存先: {rep.backup_dir}")
    if rep.warnings:
        for w in rep.warnings:
            console.print(f"[yellow]WARN:[/yellow] {w}")


@app.command()
def update(
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
    dry_run: bool = typer.Option(False, "--dry-run", help="差分確認のみ実行"),
    approve_guard_update: bool = typer.Option(False, "--approve-guard-update", help="ガード・規範ファイルの更新を明示承認して適用する"),
) -> None:
    """プロジェクト固有設定・個人モデル設定・正式仕様・テストを保護しつつハーネスを更新する。"""
    root = (path or find_project_root()).resolve()
    rep = update_project(root, dry_run=dry_run, approve_guard_update=approve_guard_update)
    console.print(
        f"Update ({rep.previous_version} -> {rep.harness_version}, dry_run={dry_run}): "
        f"created={len(rep.created_files)}, updated={len(rep.updated_files)}, ok={rep.ok}"
    )
    for w in rep.warnings:
        console.print(f"[yellow]{w}[/yellow]")
    if not rep.ok:
        raise typer.Exit(code=1)


@app.command()
def uninstall(
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
    dry_run: bool = typer.Option(False, "--dry-run", help="撤去対象のみ表示する"),
    remove_profile: bool = typer.Option(False, "--remove-profile", help="harness.yaml も削除対象に含める"),
) -> None:
    """ハーネスが追加したファイルのみを安全に撤去する（本体・仕様・テストは削除しない）。"""
    root = (path or find_project_root()).resolve()
    rep = uninstall_project(root, dry_run=dry_run, remove_profile=remove_profile)
    console.print(f"Uninstall (dry_run={dry_run}): removed={len(rep.removed_files)}, preserved={len(rep.preserved_files)}, ok={rep.ok}")
    for w in rep.warnings:
        console.print(f"[yellow]{w}[/yellow]")
    if not rep.ok:
        raise typer.Exit(code=1)


@app.command()
def doctor(
    path: Path | None = typer.Option(None, "--path", help="診断対象プロジェクトディレクトリ"),
) -> None:
    """実行環境・外部CLI・プロジェクトプロファイル・AIツール設定を診断する。"""
    root = (path or find_project_root()).resolve()
    profile_file = resolve_profile_path(root)
    openspec_local = root / "node_modules" / ".bin" / ("openspec.cmd" if os.name == "nt" else "openspec")
    openspec_exe = str(openspec_local) if openspec_local.is_file() else shutil.which("openspec")
    mkdocs_exe = Path(sys.executable).with_name("mkdocs.exe" if sys.executable.endswith(".exe") else "mkdocs")
    mkdocs_found = str(mkdocs_exe) if mkdocs_exe.is_file() else shutil.which("mkdocs")

    try:
        import PIL  # noqa: F401
        pillow_ok = True
    except ImportError:
        pillow_ok = False

    table = Table(title=f"{HARNESS_NAME} 環境診断")
    table.add_column("項目", style="cyan")
    table.add_column("状態")
    table.add_column("詳細")

    table.add_row("プロジェクトルート", "OK", str(root))
    table.add_row("Python", "OK", sys.version.split()[0])
    table.add_row("Git", "OK" if shutil.which("git") else "MISSING", shutil.which("git") or "-")
    table.add_row("Git リポジトリ", "OK" if is_git_repo(root) else "NO_GIT", get_head_commit(root) or "(初回コミット前)")
    table.add_row("プロファイル", "OK" if profile_file else "DEFAULT", str(profile_file) if profile_file else "未配置（init 推奨）")
    table.add_row("OpenSpec CLI (任意)", "OK" if openspec_exe else "NOT_INSTALLED", openspec_exe or "未導入")
    table.add_row("MkDocs Material (任意)", "OK" if mkdocs_found else "NOT_INSTALLED", mkdocs_found or "未導入")
    table.add_row("Pillow 画像比較 (任意)", "OK" if pillow_ok else "NOT_INSTALLED", "利用可能" if pillow_ok else "未導入")
    console.print(table)


@app.command()
def setup(
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """設定スキーマ検証・AIツール同期・SHA-256整合性マニフェスト・コードグラフ初期構築を実行する。"""
    root = (path or find_project_root()).resolve()
    load_project_profile(root)
    load_models_config(root)
    load_external_sources(root)
    load_agent_roles(root)
    load_workflows(root)

    sync_res = sync_all_tools(root, check_only=False)
    if not sync_res.ok:
        for err in sync_res.errors:
            console.print(f"[red]SYNC ERROR:[/red] {err}")
        raise typer.Exit(code=1)

    graph = build_code_graph(root)
    console.print(
        f"[green]setup 完了:[/green] skills={sync_res.skill_count}, "
        f"modules={graph['totals']['modules']}"
    )


@app.command()
def sync(
    check: bool = typer.Option(False, "--check", help="書き込みを行わず未同期ドリフトのみ検査する"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """共通スキル正本から対応 AI ツール設定・スキル索引・整合性マニフェストを同期する。"""
    root = (path or find_project_root()).resolve()
    res = sync_all_tools(root, check_only=check)
    if not res.ok:
        for err in res.errors:
            console.print(f"[red]ERROR:[/red] {err}")
        raise typer.Exit(code=1)
    if check:
        console.print(f"[green]sync --check PASS:[/green] {res.skill_count} スキル同期済み")
    else:
        console.print(f"[green]sync 完了:[/green] {res.skill_count} スキル -> {', '.join(res.synced_targets)}")


# === 開発ルーター・状態確認・モデル確認 ===


@app.command()
def route(
    prompt: str = typer.Option(..., "--prompt", help="自然言語の開発依頼"),
    paths: str | None = typer.Option(None, "--paths", help="変更予定パス（カンマ区切り）"),
    stage: str | None = typer.Option(None, "--stage", help="現在工程ID"),
    workflow: str | None = typer.Option(None, "--workflow", help="明示ルート (fast/standard/strict/recovery/refactor)"),
    json_output: bool = typer.Option(False, "--json", help="JSON形式で出力する"),
    project_path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """自然言語依頼から開発ルートと必要最小限の Rules / Skills / Templates を自動選択する。"""
    root = (project_path or find_project_root()).resolve()
    path_list = [p.strip() for p in paths.split(",") if p.strip()] if paths else []
    res = resolve_context_route(root, prompt=prompt, paths=path_list, stage=stage, explicit_workflow=workflow)
    if json_output:
        typer.echo(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
        return
    console.print(f"[cyan]Route:[/cyan] {res.workflow.upper()} | [cyan]Domains:[/cyan] {', '.join(res.matched_domains)}")
    console.print(f"[cyan]Roles:[/cyan] {', '.join(res.roles) or '-'}")
    console.print(f"[cyan]Rules ({len(res.rules)}):[/cyan] {', '.join(res.rules)}")
    console.print(f"[cyan]Skills ({len(res.skills)}):[/cyan] {', '.join(res.skills)}")
    console.print(f"[cyan]Templates ({len(res.templates)}):[/cyan] {', '.join(res.templates) or '-'}")
    console.print(f"[cyan]Context size:[/cyan] {res.total_chars} chars ({len(res.loaded_files)} files)")
    if res.approval_instruction:
        typer.echo(f"事前承認 ({', '.join(res.protected_paths) or '変更時'}): {res.approval_instruction}")


@app.command()
def status(
    change_id: str | None = typer.Option(None, "--change-id", help="対象変更ID"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
    json_output: bool = typer.Option(False, "--json", help="JSON形式で出力する"),
) -> None:
    """現在の開発状態・承認ガード・モデル割り当て・ワークフロー状態を表示する。"""
    root = (path or find_project_root()).resolve()
    profile = load_project_profile(root)
    models_cfg = load_models_config(root)

    payload: dict[str, object] = {
        "project": profile.project.name,
        "type": profile.project.type,
        "git_head": get_head_commit(root) if is_git_repo(root) else None,
        "default_tool": models_cfg.default_tool,
        "tool_capabilities": TOOL_CAPABILITY_MATRIX,
        "role_models": {
            role: resolve_role_model(models_cfg, role)
            for role in sorted(models_cfg.roles.keys())
        },
    }
    if change_id:
        try:
            payload["workflow_resume"] = inspect_resume_state(root, change_id)
        except Exception as exc:  # noqa: BLE001
            payload["workflow_resume_error"] = str(exc)
    if is_git_repo(root):
        gres = check_protected_changes(root, change_id=change_id)
        payload["approval_guard"] = {
            "ok": gres.ok,
            "protected_changes": gres.protected_changes,
            "errors": gres.errors,
        }

    if json_output:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    console.print_json(data=payload)


# === 承認管理（approval / guard） ===


@approval_app.command("attribution")
def approval_attribution(
    tool: str = typer.Option("generic", "--tool", help="利用中のAIツール名"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """Git の user.name から変更担当者情報を取得する（未設定時は推測せずエラー終了）。"""
    root = (path or find_project_root()).resolve()
    try:
        attr = collect_git_attribution(root, ai_tool=tool)
    except ValueError as exc:
        console.print(f"[red]ATTRIBUTION ERROR:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print_json(data=attr.model_dump())


@approval_app.command("snapshot")
def approval_snapshot(
    change_id: str = typer.Option(..., "--change-id", help="変更ID"),
    tool: str = typer.Option("generic", "--tool", help="利用中のAIツール名"),
    request: str = typer.Option("", "--request", help="依頼概要・Issue"),
    reason: str = typer.Option("", "--reason", help="変更理由"),
    proposal_json: Path | None = typer.Option(None, "--proposal-json", help="変更案JSONファイル"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """仕様・テスト・正式画像変更の一括承認前スナップショットを記録する。"""
    root = (path or find_project_root()).resolve()
    spec_changes: list[ApprovalSpecChange] = []
    test_changes: list[ApprovalTestChange] = []
    shot_changes: list[ApprovalScreenshotChange] = []
    extra_paths: list[str] = []

    if proposal_json is not None:
        raw = json.loads(proposal_json.read_text(encoding="utf-8"))
        spec_changes = [ApprovalSpecChange.model_validate(x) for x in raw.get("spec_changes", [])]
        test_changes = [ApprovalTestChange.model_validate(x) for x in raw.get("test_changes", [])]
        shot_changes = [ApprovalScreenshotChange.model_validate(x) for x in raw.get("screenshot_changes", [])]
        extra_paths = list(raw.get("allowed_extra_paths", []))

    try:
        rec, out_path = snapshot_baseline(
            root,
            change_id,
            ai_tool=tool,
            issue_or_request=request,
            spec_changes=spec_changes,
            test_changes=test_changes,
            screenshot_changes=shot_changes,
            allowed_extra_paths=extra_paths,
            change_reason=reason,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]SNAPSHOT ERROR:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]SNAPSHOT RECORDED:[/green] {out_path.relative_to(root).as_posix()} "
        f"(base={rec.base_commit}, proposal_hash={rec.proposal_hash[:12]})"
    )
    typer.echo("pending_approval — 変更案をユーザーに提示し、明示承認まで編集を停止してください。")


def _confirm_scope(change_id: str, approver: str, scope: object) -> None:
    typer.echo(json.dumps(scope, ensure_ascii=False, indent=2))
    if not typer.confirm(f"{approver} さん、{change_id} の上記変更を承認しますか？", default=False):
        raise typer.Abort()


@approval_app.command("approve")
def approval_approve(
    change_id: str = typer.Option(..., "--change-id", help="変更ID"),
    approver: str = typer.Option(..., "--approver", help="人間の承認者名（AI名不可）"),
    source: Literal["human_chat_explicit", "human_cli", "human_pr_review"] = typer.Option("human_cli", "--source"),
    note: str = typer.Option("", "--note", help="承認メモ"),
    signer: str | None = typer.Option(None, "--signer", help="OpenSSH 署名検証に使う署名者識別子"),
    partial_path: list[str] | None = typer.Option(None, "--partial-path", help="部分承認する場合の許可パス"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """人間の明示承認（一括または部分承認）を記録しハッシュ固定する。"""
    root = (path or find_project_root()).resolve()
    try:
        proposal = ApprovalRecord.model_validate_json(approval_file_path(root, change_id).read_bytes())
        if source == "human_cli":
            _confirm_scope(change_id, approver, {
                **proposal.model_dump(mode="json", include={
                    "change_reason", "spec_changes", "test_changes", "screenshot_changes", "allowed_extra_paths"
                }),
                "partial_paths": partial_path,
            })
        elif not note.strip():
            raise ValueError("チャット・PRでの明示承認内容を --note に記録してください。")
        rec, out_path = record_approval(
            root,
            change_id,
            approver,
            approval_source=source,
            approval_note=note,
            partial_paths=partial_path,
            expected_proposal_hash=proposal.proposal_hash,
            signer=signer,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]APPROVAL REJECTED:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(
        f"[green]APPROVED ({rec.status}):[/green] {out_path.relative_to(root).as_posix()} "
        f"(approver={rec.approver}, scope_hash={rec.scope_hash[:12]})"
    )


@approval_app.command("approve-add")
def approval_approve_add(
    change_id: str = typer.Option(..., "--change-id", help="変更ID"),
    approver: str = typer.Option(..., "--approver", help="人間の承認者名"),
    extra_path: list[str] = typer.Option(..., "--extra-path", help="追加許可する保護対象パス"),
    note: str = typer.Option("", "--note", help="追加承認理由"),
    signer: str | None = typer.Option(None, "--signer", help="OpenSSH 署名検証に使う署名者識別子"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """実装中に判明した追加影響範囲について追加承認を記録する。"""
    root = (path or find_project_root()).resolve()
    try:
        _confirm_scope(change_id, approver, {"extra_paths": extra_path, "reason": note})
        rec, out_path = record_additional_approval(
            root,
            change_id,
            approver,
            added_extra_paths=extra_path,
            approval_note=note,
            signer=signer,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]ADDITIONAL APPROVAL REJECTED:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]ADDITIONAL APPROVAL RECORDED:[/green] {out_path.relative_to(root).as_posix()} (revisions={len(rec.revisions)})")


@approval_app.command("check")
def approval_check(
    require_applied: bool = typer.Option(False, "--require-applied", help="承認した仕様・テストの実差分を必須にする"),
    change_id: str | None = typer.Option(None, "--change-id", help="変更ID"),
    base: str | None = typer.Option(None, "--base", help="比較基準コミット"),
    head: str | None = typer.Option(None, "--head", help="比較先コミット"),
    ci: bool = typer.Option(False, "--ci", help="CI 検証モードで実行する"),
    require_authentic_approval: bool = typer.Option(
        False, "--require-authentic-approval", help="OpenSSH 署名または CI PR 承認による真正性証明を必須化する"
    ),
    pr_approved_by: str | None = typer.Option(None, "--pr-approved-by", help="CI が取得した PR 承認者名"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """Git 差分と承認記録を照合し、未承認・範囲外変更やテスト劣化を検出する。"""
    root = (path or find_project_root()).resolve()
    if require_applied and not change_id:
        raise typer.BadParameter("--require-applied には --change-id が必要です。")
    res = check_protected_changes(
        root,
        change_id=change_id,
        require_applied=require_applied,
        base_ref=base,
        head_ref=head,
        ci_mode=ci,
        require_authentic_approval=require_authentic_approval,
        pr_approved_by=pr_approved_by,
    )
    for warn in res.warnings:
        console.print(f"[yellow]WARN:[/yellow] {warn}")
    if not res.ok:
        console.print("[red]=== APPROVAL GUARD FAILED ===[/red]")
        for err in res.errors:
            console.print(f"  - {err}")
        raise typer.Exit(code=1)
    console.print(
        f"[green]APPROVAL GUARD PASS:[/green] checked={len(res.checked_paths)}, "
        f"protected_changes={len(res.protected_changes)}, authenticity={res.authenticity_status}"
    )


# === 品質ゲート・テスト・仕様検証・トレーサビリティ・コードグラフ ===


@app.command()
def validate(
    strict: bool = typer.Option(True, "--strict/--no-strict", help="厳格モードで品質ゲートを実行する"),
    change_id: str | None = typer.Option(None, "--change-id", help="変更ID"),
    run_tests: bool = typer.Option(True, "--run-tests/--no-tests", help="設定済みテストコマンドを実行する"),
    base: str | None = typer.Option(None, "--base", help="比較基準コミット/ブランチ"),
    head: str | None = typer.Option(None, "--head", help="比較先コミット"),
    ci: bool = typer.Option(False, "--ci", help="CI 検証モードで実行する"),
    require_authentic_approval: bool = typer.Option(
        False, "--require-authentic-approval", help="OpenSSH 署名または CI PR 承認を必須化する"
    ),
    pr_approved_by: str | None = typer.Option(None, "--pr-approved-by", help="CI が取得した PR 承認者名"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """全品質ゲートを一括実行する。必須ゲート失敗時は非ゼロ終了コードを返す。"""
    root = (path or find_project_root()).resolve()
    summary = run_quality_gates(
        root,
        strict=strict,
        change_id=change_id,
        run_tests=run_tests,
        base_ref=base,
        head_ref=head,
        ci_mode=ci,
        require_authentic_approval=require_authentic_approval,
        pr_approved_by=pr_approved_by,
    )
    table = Table(title=f"品質ゲート結果 (run_id={summary.run_id})")
    table.add_column("ガード", style="cyan")
    table.add_column("対象")
    table.add_column("状態")
    table.add_column("詳細")
    for g in summary.gates:
        color = {"PASS": "green", "NOT_APPLICABLE": "dim", "FAIL": "red", "BLOCKED": "red", "NOT_RUN": "yellow"}.get(g.status, "white")
        table.add_row(g.guard, g.target, f"[{color}]{g.status}[/{color}]", g.violation or g.detail or "-")
    console.print(table)
    console.print(f"レポート保存先: {summary.report_path.relative_to(root).as_posix()}")
    if not summary.ok:
        raise typer.Exit(code=1)


@app.command()
def test(
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """プロファイルに設定されたテストコマンドを実行し結果を厳格検証する。"""
    root = (path or find_project_root()).resolve()
    profile = load_project_profile(root)
    out_dir = root / normalize_rel_path(profile.paths.artifacts_dir) / "test-results"
    res = GenericCommandTestRunner(profile).run_tests(root, out_dir)
    console.print(
        f"TestRunner [{res.adapter_name}]: status={res.status}, total={res.total_count}, "
        f"passed={res.passed_count}, failed={res.failed_count}, duration={res.duration_seconds}s"
    )
    if res.error_message:
        console.print(f"[red]{res.error_message}[/red]")
    if res.status != "PASS":
        raise typer.Exit(code=res.exit_code or 1)


@app.command("spec-check")
def spec_check(
    extra_path: list[Path] | None = typer.Option(None, "--extra-path", help="追加検査する仕様ファイル"),
    openspec_cli: bool | None = typer.Option(None, "--openspec-cli/--no-openspec-cli", help="OpenSpec CLI 実行有無"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """正式仕様の構造・frontmatter・根拠・ID一意性・リンク・契約整合性を検証する。"""
    root = (path or find_project_root()).resolve()
    rep, _ = check_specs(root, extra_paths=extra_path, run_openspec_cli=openspec_cli)
    console.print(
        f"Spec Check: checked={rep.checked_files}, valid={rep.valid_specs}, "
        f"unknowns={rep.unknown_count}, openspec_cli={rep.openspec_cli_status}"
    )
    for issue in rep.issues:
        tag = "[red]ERROR[/red]" if issue.severity == "error" else "[yellow]WARN[/yellow]"
        console.print(f"  {tag} [{issue.code}] {issue.file_path}: {issue.message}")
    if not rep.passed:
        raise typer.Exit(code=1)


@app.command()
def trace(
    strict: bool = typer.Option(False, "--strict", help="未検証仕様がある場合に非ゼロ終了する"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """仕様ID・チェックID⇔テスト実装⇔テスト実行結果の対応を集計する。"""
    root = (path or find_project_root()).resolve()
    rep = compute_traceability(root)
    console.print(
        f"Traceability: specs={len(rep.spec_entries)}, unverified_specs={rep.unverified_count}, "
        f"unverified_checks={rep.unverified_checks_count}, discovered_tests={len(rep.discovered_tests)}, "
        f"audit_issues={len(rep.test_audit_issues)}"
    )
    for issue in rep.test_audit_issues:
        console.print(f"  [red]AUDIT [{issue.code}][/red] {issue.file_path} ({issue.test_name}): {issue.message}")
    if rep.test_audit_issues or (strict and rep.unverified_count > 0):
        raise typer.Exit(code=1)


@app.command("code-graph")
def code_graph(
    show_next_id: bool = typer.Option(False, "--next-id", help="次の SPEC-XXX 採番候補を表示する"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """仕様復元用のコードグラフ（`recovery/code-graph.json`）を生成する。"""
    root = (path or find_project_root()).resolve()
    graph = build_code_graph(root)
    console.print(f"Code Graph 生成完了: {graph['totals']} -> recovery/code-graph.json")
    if show_next_id:
        console.print(f"Next Spec ID: {next_spec_id(root)}")


# === スクリーンショット検証・昇格 ===


@visual_app.command("verify")
def visual_verify(
    change_id: str | None = typer.Option(None, "--change-id", help="変更ID"),
    capture: bool = typer.Option(True, "--capture/--no-capture", help="設定済み撮影コマンドを実行してから比較する"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """UI プロジェクトのスクリーンショット撮影・RGBA差分比較・ソース鮮度検証を実行する。"""
    root = (path or find_project_root()).resolve()
    res = run_visual_verification(root, run_capture=capture, change_id=change_id, strict=True)
    color = {"PASS": "green", "NOT_APPLICABLE": "dim", "FAIL": "red", "BLOCKED": "red", "NOT_RUN": "yellow"}.get(
        res.status, "white"
    )
    console.print(f"[{color}]Visual Verification [{res.status}]:[/{color}] {res.message}")
    if res.status in ("FAIL", "BLOCKED", "NOT_RUN"):
        raise typer.Exit(code=1)


@visual_app.command("promote")
def visual_promote(
    change_id: str = typer.Option(..., "--change-id", help="変更ID"),
    accepted_by: str = typer.Option(..., "--accepted-by", help="検収承認者名（AI名不可）"),
    note: str = typer.Option("", "--note", help="検収メモ"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """承認済み・検収済みの撮影候補画像を正式画像へ昇格し再検証する。"""
    root = (path or find_project_root()).resolve()
    try:
        out = promote_approved_screenshots(root, change_id=change_id, accepted_by=accepted_by, acceptance_note=note)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]VISUAL PROMOTE REJECTED:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    for warn in out["screen_spec_warnings"]:
        console.print(f"[yellow]WARN:[/yellow] {warn}")
    console.print_json(data=out)


# === 仕様ポータル・レポート・中断再開・ワークフロー ===


@app.command("docs-build")
def docs_build(
    strict: bool = typer.Option(True, "--strict/--no-strict", help="MkDocs strict ビルド"),
    no_mkdocs: bool = typer.Option(False, "--no-mkdocs", help="中間 Markdown 生成のみ実行する"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """正式仕様から MkDocs Material 仕様ポータルを決定的に生成する。"""
    root = (path or find_project_root()).resolve()
    ok, msg = build_portal(root, strict=strict, run_mkdocs=not no_mkdocs)
    if not ok:
        console.print(f"[red]docs-build 失敗:[/red]\n{msg}")
        raise typer.Exit(code=1)
    console.print(f"[green]docs-build 成功:[/green] {msg or 'site/ を生成しました。'}")


@app.command("docs-serve")
def docs_serve(
    addr: str = typer.Option("127.0.0.1:8000", "--dev-addr", help="ローカル待ち受けアドレス"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """仕様ポータルを再生成してローカル閲覧サーバーを起動する。"""
    root = (path or find_project_root()).resolve()
    ok, msg = build_portal(root, strict=True, run_mkdocs=True)
    if not ok:
        console.print(f"[red]docs-build 失敗:[/red]\n{msg}")
        raise typer.Exit(code=1)
    profile = load_project_profile(root)
    cfg = root / normalize_rel_path(profile.paths.artifacts_dir) / "mkdocs.generated.yml"
    mkdocs_exe = Path(sys.executable).with_name("mkdocs.exe" if sys.executable.endswith(".exe") else "mkdocs")
    exe = str(mkdocs_exe) if mkdocs_exe.is_file() else (shutil.which("mkdocs") or "mkdocs")
    console.print(f"ローカル仕様ポータルを起動します: http://{addr}/")
    rc = subprocess.call([exe, "serve", "--config-file", str(cfg), "--dev-addr", addr], cwd=str(root))
    raise typer.Exit(code=rc)


@app.command()
def report(
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """検収・品質レポート（JSON / Markdown）を生成する。"""
    root = (path or find_project_root()).resolve()
    json_path, md_path, _ = generate_quality_report(root)
    console.print(f"[green]品質レポート生成完了:[/green] {md_path.relative_to(root).as_posix()} ({json_path.name})")


@app.command("review-diff")
def review_diff(
    change_id: str | None = typer.Option(None, "--change-id"),
    base: str | None = typer.Option(None, "--base"),
    head: str | None = typer.Option(None, "--head"),
    output: Path | None = typer.Option(None, "--output"),
    path: Path | None = typer.Option(None, "--path"),
) -> None:
    """4部構成レビュー用差分レポートを生成する。"""
    root = (path or find_project_root()).resolve()
    out_path, _ = generate_review_diff(root, change_id=change_id, base_ref=base, head_ref=head, output_path=output)
    console.print(f"[green]レビュー用差分生成完了:[/green] {out_path.relative_to(root).as_posix()}")


@app.command()
def resume(
    change_id: str = typer.Option(..., "--change-id", help="再開対象の変更ID"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """中断作業の基準コミット・実差分・承認整合性・完了工程・鮮度を再検証する。"""
    root = (path or find_project_root()).resolve()
    try:
        info = inspect_resume_state(root, change_id)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]RESUME ERROR:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print_json(data=info)
    if not info["approval_guard_ok"] or not info["resume_gate_ok"]:
        raise typer.Exit(code=1)


@app.command("phase-gate")
def phase_gate(
    phase: WorkflowPhase = typer.Option("validate", "--phase", help="工程名"),
    change_id: str = typer.Option(..., "--change-id", help="変更ID"),
    path: Path | None = typer.Option(None, "--path", help="対象プロジェクトディレクトリ"),
) -> None:
    """フェーズ境界ゲートを検証する。"""
    root = (path or find_project_root()).resolve()
    res = evaluate_phase_gate(root, phase=phase, change_id=change_id)
    for w in res.warnings:
        console.print(f"[yellow]WARN:[/yellow] {w}")
    if not res.ok:
        for err in res.errors:
            console.print(f"[red]PHASE GATE ERROR:[/red] {err}")
        raise typer.Exit(code=1)
    console.print(f"[green]Phase gate '{phase}' PASS for {change_id}[/green]")


@workflow_app.command("start")
def workflow_start(
    change_id: str = typer.Option(..., "--change-id"),
    issue: str = typer.Option(..., "--issue"),
    mode: WorkflowRoute = typer.Option("standard", "--mode"),
    planned_path: list[str] | None = typer.Option(None, "--planned-path"),
    path: Path | None = typer.Option(None, "--path"),
) -> None:
    """変更ワークフローを開始し基準コミットと指紋を固定する。"""
    root = (path or find_project_root()).resolve()
    try:
        out = start_workflow(root, change_id, issue=issue, mode=mode, planned_paths=planned_path)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]WORKFLOW START ERROR:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]WORKFLOW STARTED:[/green] {out.relative_to(root).as_posix()}")
    protected = json.loads(out.read_bytes())["planned_protected_paths"]
    if protected:
        typer.echo(f"編集前に approval snapshot で変更案を保存し、ユーザーの明示承認を待ってください。対象: {', '.join(protected)}")


@workflow_app.command("validate")
def workflow_validate(
    change_id: str = typer.Option(..., "--change-id"),
    path: Path | None = typer.Option(None, "--path"),
) -> None:
    """変更IDに紐付けて品質ゲート一括検証を実行する。"""
    root = (path or find_project_root()).resolve()
    res = run_workflow_validation(root, change_id)
    console.print_json(data=res)
    if not res["ok"]:
        raise typer.Exit(code=1)


@workflow_app.command("finish")
def workflow_finish(
    change_id: str = typer.Option(..., "--change-id"),
    path: Path | None = typer.Option(None, "--path"),
) -> None:
    """品質ゲート鮮度・承認ガード・独立レビューを統合検証し完了判定する。"""
    root = (path or find_project_root()).resolve()
    try:
        res = finish_workflow(root, change_id)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]WORKFLOW FINISH BLOCKED:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print_json(data=res)


@metrics_app.command("start")
def metrics_start(
    summary: str = typer.Option(..., "--summary"),
    mode: Literal["no_skills", "sdd_only", "tdd_only", "full_harness"] = typer.Option("full_harness", "--mode"),
    workflow: WorkflowRoute = typer.Option("standard", "--workflow"),
    path: Path | None = typer.Option(None, "--path"),
) -> None:
    root = (path or find_project_root()).resolve()
    rec, out = start_metric_run(root, mode=mode, workflow=workflow, task_summary=summary)
    console.print(f"RUN_ID={rec.run_id} -> {out.relative_to(root).as_posix()}")


@metrics_app.command("finish")
def metrics_finish(
    run_id: str = typer.Option(..., "--run-id"),
    human_confirmations: int = typer.Option(0, "--human-confirmations"),
    repair_attempts: int = typer.Option(0, "--repair-attempts"),
    path: Path | None = typer.Option(None, "--path"),
) -> None:
    root = (path or find_project_root()).resolve()
    rec, out = finish_metric_run(root, run_id, human_confirmations=human_confirmations, repair_attempts=repair_attempts)
    console.print(f"FINISHED {rec.run_id} -> {out.relative_to(root).as_posix()}")


@metrics_app.command("summary")
def metrics_summary(
    path: Path | None = typer.Option(None, "--path"),
) -> None:
    root = (path or find_project_root()).resolve()
    runs = list_metric_runs(root)
    console.print(f"Recorded metric runs: {len(runs)}")
    for item in runs:
        console.print(f"  - {item.run_id} [{item.experiment_mode}/{item.workflow}] tokens={item.token_usage.status}: {item.task_summary}")
