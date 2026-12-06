"""オプション Unity バッチテスト実行アダプター（ゲーム固有情報除去済み）。

@file src/harness/adapters/unity/runner.py
@description ProjectSettings/ProjectVersion.txt からの Unity Editor 解決、
    Temp/UnityLockfile によるロック検知、EditMode/PlayMode バッチテスト実行、
    NUnit XML の厳格解析を共通 AdapterResult 形式で返す。

Why:
    参照元で実証された安全な Unity バッチ検証機能を、Unity を使わないプロジェクトへ
    一切依存を強制せずオプションアダプターとして再利用可能にするため。
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Literal

from harness.adapters.command import parse_nunit_xml
from harness.core.models import AdapterResult

EDITOR_VERSION_RE = re.compile(r"^m_EditorVersion:\s*(\S+)", re.MULTILINE)


def read_unity_version(project_path: Path) -> str | None:
    """`ProjectSettings/ProjectVersion.txt` からエディタバージョンを読み取る。"""
    ver_file = project_path / "ProjectSettings" / "ProjectVersion.txt"
    if not ver_file.is_file():
        return None
    match = EDITOR_VERSION_RE.search(ver_file.read_text(encoding="utf-8", errors="replace"))
    return match.group(1) if match else None


def find_unity_editor(project_path: Path) -> Path | None:
    """環境変数 `UNITY_EDITOR_PATH` または OS 標準の Unity Hub パスからエディタ実行ファイルを探す。"""
    env_path = os.environ.get("UNITY_EDITOR_PATH")
    if env_path and Path(env_path).is_file():
        return Path(env_path)

    version = read_unity_version(project_path)
    if not version:
        return None

    candidates = [
        Path(rf"C:\Program Files\Unity\Hub\Editor\{version}\Editor\Unity.exe"),
        Path(f"/Applications/Unity/Hub/Editor/{version}/Unity.app/Contents/MacOS/Unity"),
        Path.home() / "Unity" / "Hub" / "Editor" / version / "Editor" / "Unity",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def is_unity_project_locked(project_path: Path) -> bool:
    """別プロセスの Unity Editor がプロジェクトを開いているか（`Temp/UnityLockfile`）を判定する。"""
    return (project_path / "Temp" / "UnityLockfile").is_file()


class UnityTestRunner:
    """共通 TestRunner プロトコルを満たすオプション Unity テストランナー。"""

    def __init__(
        self,
        platform: Literal["EditMode", "PlayMode"] = "EditMode",
        timeout_seconds: int = 300,
    ) -> None:
        self.platform = platform
        self.timeout_seconds = timeout_seconds

    def run_tests(self, repo_root: Path, output_dir: Path) -> AdapterResult:
        project = repo_root.resolve()
        out_dir = output_dir.resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        xml_path = out_dir / f"test-results-{self.platform}.xml"
        log_path = out_dir / f"unity-test-{self.platform}.log"

        if is_unity_project_locked(project):
            return AdapterResult(
                adapter_type="TestRunner",
                adapter_name=f"unity-{self.platform}",
                status="BLOCKED",
                exit_code=3,
                error_message="UNITY_PROJECT_LOCKED: Temp/UnityLockfile が存在するためバッチテストを中断しました。",
            )

        editor = find_unity_editor(project)
        if editor is None:
            return AdapterResult(
                adapter_type="TestRunner",
                adapter_name=f"unity-{self.platform}",
                status="BLOCKED",
                exit_code=2,
                error_message="対応バージョンの Unity Editor が見つかりません（UNITY_EDITOR_PATH を確認してください）。",
            )

        if xml_path.exists():
            xml_path.unlink()

        cmd = [
            str(editor),
            "-batchmode",
            "-nographics",
            "-projectPath",
            str(project),
            "-runTests",
            "-testPlatform",
            self.platform,
            "-testResults",
            str(xml_path),
            "-logFile",
            str(log_path),
        ]
        started = time.perf_counter()
        try:
            proc = subprocess.run(cmd, timeout=self.timeout_seconds, capture_output=True, text=True, shell=False)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            return AdapterResult(
                adapter_type="TestRunner",
                adapter_name=f"unity-{self.platform}",
                status="BLOCKED",
                exit_code=124,
                duration_seconds=round(time.perf_counter() - started, 3),
                error_message=f"Unity テスト実行が {self.timeout_seconds} 秒でタイムアウトしました。",
            )

        duration = round(time.perf_counter() - started, 3)
        ok, total, passed, failed, skipped, msg = parse_nunit_xml(xml_path)
        evidence = [str(p) for p in (xml_path, log_path) if p.is_file()]
        return AdapterResult(
            adapter_type="TestRunner",
            adapter_name=f"unity-{self.platform}",
            status="PASS" if ok and rc == 0 else "FAIL",
            exit_code=0 if ok and rc == 0 else (rc or 1),
            duration_seconds=duration,
            total_count=total,
            passed_count=passed,
            failed_count=failed,
            skipped_count=skipped,
            log_path=str(log_path) if log_path.is_file() else None,
            evidence_paths=evidence,
            error_message="" if ok and rc == 0 else (msg or f"Unity 終了コード {rc}"),
        )
