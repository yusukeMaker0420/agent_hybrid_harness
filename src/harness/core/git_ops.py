"""UTF-8 安全な Git 操作および変更者情報取得モジュール。

@file src/harness/core/git_ops.py
@description Git コマンドの安全な実行（シェル展開なし・UTF-8・quotePath 無効）、
    変更ファイル一覧と unified diff の取得、および `git config --get user.name` からの
    変更者情報取得を行う。

Why:
    要件24に基づき、変更担当者の取得には Git の `user.name` を利用しつつ、端末名や
    メールアドレス等の不要な個人情報を自動収集しない。また `user.name` が未設定のときに
    AI が推測や固定値で埋めることを防ぐため、明示的なエラーを送出する。
"""

from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path

from harness.core.models import ApprovalAttribution
from harness.core.paths import normalize_rel_path

# === Git コマンドラッパー ===


def run_git(repo_root: Path, args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    """UTF-8・quotePath 無効・引数配列形式で git を実行する（コマンドインジェクション防止）。"""
    return subprocess.run(
        ["git", "--no-replace-objects", "-c", "core.quotePath=false", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def is_git_repo(repo_root: Path) -> bool:
    """対象ディレクトリが Git リポジトリ配下であるか確認する。"""
    proc = run_git(repo_root, ["rev-parse", "--is-inside-work-tree"])
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def get_head_commit(repo_root: Path) -> str | None:
    """現在の HEAD コミット SHA を返す。初回コミット前は None を返す。"""
    proc = run_git(repo_root, ["rev-parse", "HEAD"])
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def resolve_commit(repo_root: Path, ref: str) -> str:
    """Git 参照を厳密にコミット SHA へ解決する（`--end-of-options` でフラグ注入を防止）。"""
    proc = run_git(repo_root, ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"])
    if proc.returncode != 0:
        raise ValueError(f"GIT_REF_INVALID: Git コミット '{ref}' を解決できません。")
    return proc.stdout.strip()


def resolve_tree(repo_root: Path, ref: str) -> str:
    """Git 参照をツリーオブジェクトへ解決する（インデックスの write-tree 検査に対応）。"""
    proc = run_git(repo_root, ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{tree}}"])
    if proc.returncode != 0:
        raise ValueError(f"GIT_REF_INVALID: Git ツリー参照 '{ref}' を解決できません。")
    return proc.stdout.strip()


def read_file_at_ref(repo_root: Path, ref: str, rel_path: str) -> str | None:
    """指定 Git 参照時点のファイル内容を安全に読み出す（存在しない場合は None）。

    Why:
        作業ツリーの `harness.yaml` やテスト/仕様ファイルを直接書き換えてガードを回避する
        攻撃・改変を検出するため、信頼された基準コミット/ブランチ側の内容を取得できるようにする。
    """
    tree_sha = resolve_tree(repo_root, ref)
    norm_path = normalize_rel_path(rel_path)
    proc = run_git(repo_root, ["show", f"{tree_sha}:{norm_path}"])
    if proc.returncode != 0:
        return None
    return proc.stdout


def is_ancestor(repo_root: Path, ancestor_ref: str, descendant_ref: str) -> bool:
    """`ancestor_ref` が `descendant_ref` の祖先コミットであるか判定する。"""
    anc_sha = resolve_commit(repo_root, ancestor_ref)
    desc_sha = resolve_commit(repo_root, descendant_ref)
    proc = run_git(repo_root, ["merge-base", "--is-ancestor", anc_sha, desc_sha])
    return proc.returncode == 0


def list_working_dirty_paths(repo_root: Path) -> list[str]:
    """作業ツリーおよびインデックスの未コミット変更（未追跡含む）の相対パス一覧を返す。"""
    proc = run_git(repo_root, ["status", "--porcelain"])
    if proc.returncode != 0:
        return []
    paths: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip()
        raw_path = normalize_rel_path(raw_path.strip('"'))
        if raw_path:
            paths.append(raw_path)
    return sorted(set(paths))


def collect_changed_entries(
    repo_root: Path,
    base_commit: str | None = None,
    head_ref: str | None = None,
) -> tuple[dict[str, str], str]:
    """変更ファイルごとのステータス（A/M/D）と unified diff (`-U0`) を取得する。"""
    entries: dict[str, str] = {}
    diff_chunks: list[str] = []

    if base_commit and head_ref:
        ns_proc = run_git(repo_root, ["diff", "--name-status", base_commit, head_ref])
        df_proc = run_git(repo_root, ["diff", "-U0", base_commit, head_ref])
    elif base_commit:
        ns_proc = run_git(repo_root, ["diff", "--name-status", base_commit])
        df_proc = run_git(repo_root, ["diff", "-U0", base_commit])
    else:
        head = get_head_commit(repo_root)
        if head:
            ns_proc = run_git(repo_root, ["diff", "--name-status", "HEAD"])
            df_proc = run_git(repo_root, ["diff", "-U0", "HEAD"])
        else:
            ns_proc = run_git(repo_root, ["diff", "--cached", "--name-status"])
            df_proc = run_git(repo_root, ["diff", "--cached", "-U0"])

    if ns_proc.returncode != 0 or df_proc.returncode != 0:
        raise ValueError(ns_proc.stderr.strip() or df_proc.stderr.strip() or "Git diff の取得に失敗しました。")

    if df_proc.stdout:
        diff_chunks.append(df_proc.stdout)

    for line in ns_proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status_code = parts[0].strip()
        if status_code.startswith("R") and len(parts) >= 3:
            entries[normalize_rel_path(parts[1])] = "D"
            entries[normalize_rel_path(parts[2])] = "A"
        else:
            entries[normalize_rel_path(parts[1])] = status_code[0]

    # CI の 2コミット比較以外では、作業ツリーの未追跡新規ファイルも検出対象に含める
    if not (base_commit and head_ref):
        ut_proc = run_git(repo_root, ["ls-files", "--others", "--exclude-standard"])
        if ut_proc.returncode != 0:
            raise ValueError(ut_proc.stderr.strip() or "Git ls-files の取得に失敗しました。")
        for line in ut_proc.stdout.splitlines():
            rel = normalize_rel_path(line.strip())
            if rel:
                entries.setdefault(rel, "A")

    return entries, "\n".join(diff_chunks)


# === 変更者情報取得（個人情報保護設計） ===


def collect_git_attribution(
    repo_root: Path,
    ai_tool: str = "generic",
    issue_or_request: str = "",
) -> ApprovalAttribution:
    """Git 設定の `user.name` と現在日時を取得する。未設定時は推測補完せず例外を送出する。

    Why:
        端末名やメールアドレス等の不要な個人情報を収集・公開しないため、
        `user.name`（本人認証の証明ではない旨を明記）と日時・利用ツールのみを取得する。
    """
    proc = run_git(repo_root, ["config", "--get", "user.name"])
    git_user = proc.stdout.strip() if proc.returncode == 0 else ""
    if not git_user:
        raise ValueError(
            "MISSING_GIT_USER_NAME: `git config --get user.name` が未設定です。"
            "推測や固定値での補完は禁止されています。`git config user.name \"<name>\"` を設定してください。"
        )
    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    return ApprovalAttribution(
        git_user_name=git_user,
        ai_tool=ai_tool.strip() or "generic",
        recorded_at=now_iso,
        issue_or_request=issue_or_request.strip(),
    )
