"""危険操作・コマンドインジェクション・シークレット漏洩検証モジュール。

@file src/harness/guards/safety.py
@description コマンド配列の安全性検査（破壊的Git、force-push、本番DB/クラウド/IAM変更、
    外部スクリプトのパイプ実行、シェルインジェクション文字、作業ディレクトリ外パス参照）、
    およびログ・出力テキストからのシークレット検出・マスキングを提供する。

Why:
    要件30「危険操作の判定を単純なコマンド文字列のブラックリストだけに依存しないこと」に従い、
    1) 引数配列実行（shell=False）の強制、2) 作業ディレクトリ閉じ込め（ensure_within_repo）、
    3) 許可コマンドリスト（設定時）、4) 高リスク操作の構造検査、5) シークレット出力マスキングの
    多層防御で安全性を高める。ローカル同一OS権限での限界もドキュメントで明示する。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from harness.core.models import SafetyPolicy
from harness.core.paths import ensure_within_repo

# === 危険操作・コマンドインジェクション・シークレット検出ルール ===

SHELL_META_RE = re.compile(r"[;&|`$<>]|\$\(|\r|\n")

DANGEROUS_COMMAND_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "DESTRUCTIVE_GIT",
        re.compile(r"\bgit\s+(?:push\b.*(?:--force\b|-f\b|--force-with-lease\b)|reset\s+--hard\b|clean\s+-[a-z]*f|branch\s+-D\b|checkout\s+--\s+\.)", re.I),
        "破壊的 Git 操作または force-push は人間の明示承認なしに実行できません。",
    ),
    (
        "UNAPPROVED_GIT_PUSH",
        re.compile(r"\bgit\s+push\b", re.I),
        "リモートへの git push は人間の明示承認が必要です。",
    ),
    (
        "PRODUCTION_DB_RISK",
        re.compile(r"(?:(?:postgres|mysql|mongodb|mssql|redis)://[^\s]*(?:prod|production)|DROP\s+(?:DATABASE|SCHEMA)\b|TRUNCATE\s+TABLE\b)", re.I),
        "本番DB接続または破壊的DB操作の疑いがあります。",
    ),
    (
        "CLOUD_OR_IAM_MUTATION",
        re.compile(r"\b(?:terraform\s+(?:apply|destroy)|aws\s+(?:iam|s3\s+rb|ec2\s+terminate|rds\s+delete)|gcloud\s+(?:iam|projects\s+delete)|az\s+(?:ad|group\s+delete)|kubectl\s+delete)\b", re.I),
        "クラウドリソースまたは IAM 設定の変更・削除は人間の明示承認なしに実行できません。",
    ),
    (
        "PRIVILEGE_OR_OS_MUTATION",
        re.compile(r"\b(?:sudo|su\b|runas|chmod\s+777|chown\s+-R|rm\s+-[a-z]*r[a-z]*f\s+/|format-volume|reg\s+add|sc\s+delete)\b", re.I),
        "管理者権限の使用またはOS設定・ルートファイルシステムの破壊的操作は禁止されています。",
    ),
    (
        "REMOTE_SCRIPT_EXECUTION",
        re.compile(r"(?:\b(?:curl|wget|irm|iwr)\b.*\|\s*(?:sh|bash|zsh|pwsh|powershell|iex)\b|\biex\s*\()", re.I),
        "未検証の外部スクリプトの直接実行は禁止されています。",
    ),
]

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("GITHUB_FINE_GRAINED_TOKEN", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("GENERIC_API_KEY", re.compile(r"\b(?:sk-[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{35})\b")),
    ("PRIVATE_KEY_HEADER", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    (
        "CREDENTIAL_ASSIGNMENT",
        re.compile(r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|password|passwd|db_password)\s*[:=]\s*['\"]?([A-Za-z0-9_\-./+=]{12,})['\"]?"),
    ),
]


@dataclass
class SafetyFinding:
    """安全性検証で検出された違反。"""

    code: str
    message: str


@dataclass
class SafetyCheckResult:
    """安全性検証の結果。"""

    ok: bool
    findings: list[SafetyFinding] = field(default_factory=list)


# === コマンド・パス安全性検証 ===


def validate_command_args(
    args: list[str],
    *,
    repo_root: Path | None = None,
    policy: SafetyPolicy | None = None,
) -> SafetyCheckResult:
    """引数配列として渡されたコマンドの安全性を多層検証する。

    Why:
        `shell=True` によるコマンドインジェクションを防ぎつつ、引数内のシェルメタ文字、
        許可コマンド外のバイナリ実行、危険な引数組み合わせ、リポジトリ外へのパス脱出を検出する。
    """
    findings: list[SafetyFinding] = []
    if not args or not args[0].strip():
        return SafetyCheckResult(
            ok=False,
            findings=[SafetyFinding(code="EMPTY_COMMAND", message="実行コマンドが空です。")],
        )

    executable = Path(args[0]).name.lower()
    if executable in {"sh", "bash", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh"} and any(
        flag in args[1:] for flag in ("-c", "/c", "-Command", "-EncodedCommand")
    ):
        # シェル呼び出し自体をコマンドインジェクション面として警戒
        findings.append(
            SafetyFinding(
                code="COMMAND_INJECTION_RISK",
                message=f"シェル経由の任意文字列実行 ({args[0]}) は許可されていません。直接実行バイナリと引数配列を使用してください。",
            )
        )

    for token in args:
        if SHELL_META_RE.search(token):
            findings.append(
                SafetyFinding(
                    code="COMMAND_INJECTION_RISK",
                    message=f"引数にシェル制御文字または改行が含まれています: {token!r}",
                )
            )

    joined = " ".join(args)
    for code, pattern, msg in DANGEROUS_COMMAND_RULES:
        if pattern.search(joined):
            findings.append(SafetyFinding(code=code, message=msg))

    if policy is not None:
        if policy.allowed_commands:
            allowed_norm = {Path(item).name.lower() for item in policy.allowed_commands}
            if executable not in allowed_norm:
                findings.append(
                    SafetyFinding(
                        code="COMMAND_NOT_ALLOWED",
                        message=f"コマンド '{executable}' は safety.allowed_commands に登録されていません。",
                    )
                )
        for custom_pat in policy.forbidden_command_patterns:
            try:
                if re.search(custom_pat, joined, re.I):
                    findings.append(
                        SafetyFinding(
                            code="FORBIDDEN_COMMAND_PATTERN",
                            message=f"禁止パターン '{custom_pat}' に一致するコマンドです。",
                        )
                    )
            except re.error:
                findings.append(
                    SafetyFinding(
                        code="INVALID_SAFETY_PATTERN",
                        message=f"safety.forbidden_command_patterns の正規表現が不正です: {custom_pat}",
                    )
                )

    if repo_root is not None:
        for token in args[1:]:
            if token.startswith("-"):
                continue
            if ".." in token.replace("\\", "/").split("/"):
                try:
                    ensure_within_repo(repo_root, token, forbid_symlinks=True)
                except ValueError as exc:
                    findings.append(SafetyFinding(code="WORKSPACE_ESCAPE", message=str(exc)))

    return SafetyCheckResult(ok=len(findings) == 0, findings=findings)


# === シークレット検出・ログマスキング ===


def scan_text_for_secrets(text: str) -> list[SafetyFinding]:
    """テキスト内に認証情報・APIキー・秘密鍵が含まれていないか検出する。"""
    findings: list[SafetyFinding] = []
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            findings.append(
                SafetyFinding(
                    code=f"SECRET_DETECTED:{name}",
                    message=f"機密情報パターン（{name}）を検出しました。",
                )
            )
    return findings


def redact_secrets(text: str) -> str:
    """ログ出力前に既知のシークレットパターンを `[REDACTED]` へマスクする。"""
    masked = text
    for _, pattern in SECRET_PATTERNS:
        masked = pattern.sub("[REDACTED]", masked)
    return masked
