"""パス正規化・作業ディレクトリ閉じ込め・グロブ照合モジュール。

@file src/harness/core/paths.py
@description パストラバーサル（`..`）、絶対パス指定、シンボリックリンク・ジャンクション経由の
    作業ディレクトリ外アクセスを機械的に拒否し、OS差異を吸収した POSIX パス照合を提供する。

Why:
    保護対象の判定や承認ファイルの読み込みが相対パス文字列の揺れ（Windows `\\` vs POSIX `/`）や
    シンボリックリンクによる制限回避で破られるのを防ぐため、全モジュールが共通の安全なパス境界を経由する。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath

# === POSIX 正規化・グロブ照合 ===


def normalize_rel_path(raw_path: str) -> str:
    """パス区切りを POSIX (`/`) へ統一し、先頭の `./` を除去する。"""
    return raw_path.replace("\\", "/").lstrip("./")


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """`**` を含む POSIX パスグロブを厳密な正規表現へ変換する。"""
    norm = normalize_rel_path(pattern)
    parts: list[str] = []
    idx = 0
    while idx < len(norm):
        if norm[idx : idx + 3] == "**/":
            parts.append("(?:.+/)?")
            idx += 3
        elif norm[idx : idx + 2] == "**":
            parts.append(".*")
            idx += 2
        elif norm[idx] == "*":
            parts.append("[^/]*")
            idx += 1
        elif norm[idx] == "?":
            parts.append("[^/]")
            idx += 1
        else:
            parts.append(re.escape(norm[idx]))
            idx += 1
    return re.compile("^" + "".join(parts) + "$")


def matches_any_glob(rel_path: str, patterns: list[str]) -> bool:
    """相対パスがいずれかのグロブパターンに一致するか判定する。"""
    norm = normalize_rel_path(rel_path)
    return any(glob_to_regex(pattern).match(norm) for pattern in patterns)


# === 作業ディレクトリ閉じ込め・シンボリックリンク検証 ===


def _has_symlink_component(root: Path, candidate: Path) -> bool:
    """root から candidate までの経路上（自身含む）にシンボリックリンク/ジャンクションがあるか確認する。"""
    try:
        rel_parts = candidate.relative_to(root).parts
    except ValueError:
        return True
    current = root
    for part in rel_parts:
        current = current / part
        if current.is_symlink():
            return True
        if hasattr(current, "is_junction") and current.is_junction():
            return True
    return False


def ensure_within_repo(
    repo_root: Path,
    relative_or_path: str | Path,
    *,
    forbid_symlinks: bool = True,
    must_exist: bool = False,
) -> Path:
    """対象パスがリポジトリルート配下に厳密に収まることを検証し解決済みパスを返す。

    Args:
        repo_root: リポジトリのルートディレクトリ。
        relative_or_path: 検証対象の相対パスまたは Path。
        forbid_symlinks: True の場合、経路上のシンボリックリンク・ジャンクションを拒否する。
        must_exist: True の場合、対象が存在しないときに FileNotFoundError を送出する。

    Raises:
        ValueError: パストラバーサル、絶対パスによる脱出、またはシンボリックリンク経由の回避を検出した場合。
        FileNotFoundError: must_exist=True でファイル/ディレクトリが存在しない場合。
    """
    resolved_root = repo_root.resolve()
    raw_str = str(relative_or_path)

    if "\x00" in raw_str:
        raise ValueError(f"PATH_INVALID: NUL バイトを含むパスは許可されません: {raw_str!r}")

    if isinstance(relative_or_path, str):
        posix = PurePosixPath(raw_str.replace("\\", "/"))
        if posix.is_absolute() or ".." in posix.parts:
            raise ValueError(f"PATH_ESCAPE: リポジトリ外の相対参照は禁止されています: {raw_str}")
        if len(raw_str) >= 2 and raw_str[1] == ":" and raw_str[0].isalpha():
            raise ValueError(f"PATH_ESCAPE: ドライブ絶対パスは許可されません: {raw_str}")
        candidate = resolved_root / raw_str
    else:
        candidate = relative_or_path if relative_or_path.is_absolute() else (resolved_root / relative_or_path)

    if forbid_symlinks and _has_symlink_component(resolved_root, candidate):
        raise ValueError(f"SYMLINK_FORBIDDEN: シンボリックリンク経由のアクセスは禁止されています: {raw_str}")

    resolved_target = candidate.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError(f"PATH_ESCAPE: リポジトリ外のパスへアクセスできません: {raw_str}")

    if must_exist and not resolved_target.exists():
        raise FileNotFoundError(f"対象パスが存在しません: {raw_str}")

    return resolved_target


def sha256_file(path: Path) -> str:
    """ファイル内容を改行変換せず生バイト列のまま SHA-256 計算する。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()
