"""汎用コマンド実行型技術アダプター。

@file src/harness/adapters/command.py
@description プロジェクトプロファイル（`harness.yaml`）に設定されたコマンド配列を実行し、
    JUnit XML / NUnit XML / JSON / 終了コードから共通の AdapterResult を生成する。

Why:
    利用者が新しい言語やフレームワーク向けに専用プラグインを書かなくても、
    テスト・ビルド・静的解析・DB検証・スクリーンショット撮影コマンドを設定するだけで
    直ちに安全かつ機械検証可能なハーネスへ導入できるようにするため。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from xml.etree import ElementTree as ET

from harness.core.models import AdapterResult, ProjectProfile
from harness.core.paths import ensure_within_repo
from harness.guards.safety import redact_secrets, validate_command_args

# === テスト結果レポート厳格パーサー ===


def parse_junit_xml(xml_path: Path) -> tuple[bool, int, int, int, int, str]:
    """JUnit XML を厳格解析する。欠損・不正・0件・失敗/スキップありを明確に区別する。"""
    if not xml_path.is_file():
        return False, 0, 0, 0, 0, f"テスト結果 XML が存在しません: {xml_path}"
    try:
        root = ET.parse(xml_path).getroot()
    except (ET.ParseError, OSError, LookupError) as exc:
        return False, 0, 0, 0, 0, f"JUnit XML 解析エラー: {exc}"

    if root.tag not in {"testsuite", "testsuites"}:
        return False, 0, 0, 0, 0, f"想定外のルート要素です: <{root.tag}>"

    cases = list(root.iter("testcase"))
    total = len(cases)
    failed = 0
    skipped = 0
    for tc in cases:
        if tc.find("failure") is not None or tc.find("error") is not None:
            failed += 1
        elif tc.find("skipped") is not None:
            skipped += 1
    passed = total - failed - skipped
    for suite in [*root.iter("testsuites"), *root.iter("testsuite")]:
        if "tests" in suite.attrib and suite.get("tests") != str(sum(1 for _ in suite.iter("testcase"))):
            return False, total, passed, failed, skipped, "JUnit 集計とテストケース件数が一致しません。"
        for key in ("errors", "failures", "skipped", "disabled"):
            if suite.get(key, "0") != "0":
                return False, total, passed, failed, skipped, f"JUnit 集計に未通過があります: {key}={suite.get(key)}"

    if total == 0:
        return False, 0, 0, 0, 0, "実行されたテストが 0 件のため不合格と判定しました。"
    if failed > 0:
        return False, total, passed, failed, skipped, f"失敗テストが {failed} 件あります。"
    if skipped > 0:
        return False, total, passed, failed, skipped, f"スキップされたテストが {skipped} 件あります。"
    return True, total, passed, failed, skipped, ""


def parse_nunit_xml(xml_path: Path) -> tuple[bool, int, int, int, int, str]:
    """NUnit3 XML を厳格解析する。"""
    if not xml_path.is_file():
        return False, 0, 0, 0, 0, f"NUnit XML が存在しません: {xml_path}"
    try:
        root = ET.parse(xml_path).getroot()
    except (ET.ParseError, OSError, LookupError) as exc:
        return False, 0, 0, 0, 0, f"NUnit XML 解析エラー: {exc}"

    cases = list(root.iter("test-case"))
    keys = ("total", "passed", "failed", "skipped", "inconclusive")
    if any(not re.fullmatch(r"[0-9]{1,18}", root.get(key, "0")) for key in keys):
        return False, 0, 0, 0, 0, "NUnit の件数が不正です。"
    total = int(root.attrib.get("total", len(cases)))
    passed = int(root.attrib.get("passed", sum(1 for c in cases if c.attrib.get("result") == "Passed")))
    failed = int(root.attrib.get("failed", sum(1 for c in cases if c.attrib.get("result") == "Failed")))
    skipped = int(root.attrib.get("skipped", sum(1 for c in cases if c.attrib.get("result") == "Skipped")))
    inconclusive = int(
        root.attrib.get("inconclusive", sum(1 for c in cases if c.attrib.get("result") == "Inconclusive"))
    )

    if total == 0 or len(cases) == 0:
        return False, 0, 0, 0, 0, "実行されたテストが 0 件のため不合格と判定しました。"
    if (failed or inconclusive or skipped or passed != total or total != len(cases)
            or root.get("result", "Passed") != "Passed" or any(c.get("result") != "Passed" for c in cases)):
        return (
            False,
            total,
            passed,
            failed + inconclusive,
            skipped,
            f"NUnit テスト結果に異常があります (passed={passed}, failed={failed}, skipped={skipped}, inconclusive={inconclusive})。",
        )
    return True, total, passed, 0, 0, ""


def parse_json_test_report(json_path: Path) -> tuple[bool, int, int, int, int, str]:
    """汎用 JSON テスト結果（`{total, passed, failed, skipped}` または Node/Jest/Vitest 形式）を解析する。"""
    if not json_path.is_file():
        return False, 0, 0, 0, 0, f"JSON テスト結果が存在しません: {json_path}"
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, 0, 0, 0, 0, f"JSON テスト結果の解析に失敗しました: {exc}"
    if not isinstance(data, dict):
        return False, 0, 0, 0, 0, "JSON テスト結果がオブジェクト形式ではありません。"

    counts: list[int] = []
    for key, alias in (("total", "numTotalTests"), ("passed", "numPassedTests"),
                       ("failed", "numFailedTests"), ("skipped", "numPendingTests")):
        values = [data[k] for k in (key, alias) if k in data]
        if any(type(v) is not int or v < 0 or v != values[0] for v in values):
            return False, 0, 0, 0, 0, f"JSON のテスト件数が不正です: {key}"
        counts.append(values[0] if values else 0)
    total, passed, failed, skipped = counts
    if data.get("success", True) is not True or data.get("numFailedTestSuites", 0):
        return False, total, passed, failed, skipped, "JSON に失敗したテストスイートがあります。"

    if total == 0:
        return False, 0, 0, 0, 0, "実行されたテストが 0 件のため不合格と判定しました。"
    if failed > 0 or skipped > 0 or passed != total:
        return False, total, passed, failed, skipped, f"テスト結果に未通過があります (passed={passed}, failed={failed}, skipped={skipped})。"
    return True, total, passed, failed, skipped, ""


# === 安全なコマンド実行基盤 ===


def _resolve_executable(args: list[str]) -> list[str]:
    """`python` 指定時に現在の実行インタプリタへ解決するなど最小限の移植性補助を行う。"""
    if not args:
        return args
    resolved = list(args)
    if resolved[0] == "{python}" or resolved[0] == "python" and not _which("python"):
        resolved[0] = sys.executable
    return resolved


def _which(name: str) -> str | None:
    import shutil

    return shutil.which(name)


def run_safe_command(
    repo_root: Path,
    args: list[str],
    *,
    adapter_type: str,
    adapter_name: str,
    log_path: Path,
    timeout_seconds: int = 120,
    profile: ProjectProfile | None = None,
) -> AdapterResult:
    """安全性検証を通過したコマンドを引数配列（shell=False）で実行し、マスク済みログと共通結果を返す。"""
    if not args:
        return AdapterResult(
            adapter_type=adapter_type,
            adapter_name=adapter_name,
            status="NOT_APPLICABLE",
            not_run_reason="対象コマンドがプロファイルに未設定です。",
        )

    safety = validate_command_args(
        args,
        repo_root=repo_root,
        policy=profile.safety if profile else None,
    )
    if not safety.ok:
        reasons = "; ".join(f"[{f.code}] {f.message}" for f in safety.findings)
        return AdapterResult(
            adapter_type=adapter_type,
            adapter_name=adapter_name,
            status="BLOCKED",
            exit_code=2,
            error_message=f"安全性ガードによりコマンド実行を拒否しました: {reasons}",
        )

    cmd = _resolve_executable(args)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    env = os.environ.copy()
    env.setdefault("CI", "1")
    env.setdefault("OPENSPEC_TELEMETRY", "0")

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            shell=False,
        )
        duration = round(time.perf_counter() - started, 3)
        raw_log = (proc.stdout or "") + ("\n--- STDERR ---\n" + proc.stderr if proc.stderr else "")
        masked_log = redact_secrets(raw_log)
        log_path.write_text(masked_log, encoding="utf-8", newline="\n")

        rel_log = (
            log_path.relative_to(repo_root).as_posix()
            if log_path.resolve().is_relative_to(repo_root.resolve())
            else str(log_path)
        )
        return AdapterResult(
            adapter_type=adapter_type,
            adapter_name=adapter_name,
            status="PASS" if proc.returncode == 0 else "FAIL",
            exit_code=proc.returncode,
            duration_seconds=duration,
            log_path=rel_log,
            evidence_paths=[rel_log],
            error_message="" if proc.returncode == 0 else f"終了コード {proc.returncode} で失敗しました。",
        )
    except subprocess.TimeoutExpired:
        duration = round(time.perf_counter() - started, 3)
        return AdapterResult(
            adapter_type=adapter_type,
            adapter_name=adapter_name,
            status="BLOCKED",
            exit_code=124,
            duration_seconds=duration,
            error_message=f"タイムアウト（{timeout_seconds}秒）により中断されました。",
        )
    except OSError as exc:
        duration = round(time.perf_counter() - started, 3)
        return AdapterResult(
            adapter_type=adapter_type,
            adapter_name=adapter_name,
            status="BLOCKED",
            exit_code=127,
            duration_seconds=duration,
            error_message=f"コマンドを実行できませんでした: {exc}",
        )


# === 汎用コマンドアダプター実装 ===


class GenericCommandTestRunner:
    """任意テストコマンドを実行し、結果ファイルと0件テストを厳格検証する汎用 TestRunner。"""

    def __init__(self, profile: ProjectProfile) -> None:
        self.profile = profile

    def run_tests(self, repo_root: Path, output_dir: Path) -> AdapterResult:
        cmd = self.profile.commands.test
        if not cmd:
            return AdapterResult(
                adapter_type="TestRunner",
                adapter_name="generic-command",
                status="NOT_RUN",
                not_run_reason="harness.yaml の commands.test が未設定です。",
            )

        # 古い結果ファイルの再利用を防止するため実行前に既存結果ファイルを削除
        results_rel = self.profile.commands.test_results_path
        results_file: Path | None = None
        if results_rel and self.profile.commands.test_results_format != "exit_code":
            results_file = ensure_within_repo(repo_root, results_rel, forbid_symlinks=True)
            results_file.parent.mkdir(parents=True, exist_ok=True)
            if results_file.is_file():
                results_file.unlink()

        log_path = output_dir / "test-run.log"
        res = run_safe_command(
            repo_root,
            cmd,
            adapter_type="TestRunner",
            adapter_name="generic-command",
            log_path=log_path,
            timeout_seconds=self.profile.timeouts.test_seconds,
            profile=self.profile,
        )
        if res.status == "BLOCKED":
            return res

        fmt = self.profile.commands.test_results_format
        if fmt != "exit_code":
            if results_file is None or not results_file.is_file():
                res.status = "FAIL"
                res.exit_code = res.exit_code or 2
                res.error_message = f"必須テスト結果ファイルが生成されませんでした: {results_rel}"
                return res

            if fmt == "junit_xml":
                ok, total, passed, failed, skipped, msg = parse_junit_xml(results_file)
            elif fmt == "nunit_xml":
                ok, total, passed, failed, skipped, msg = parse_nunit_xml(results_file)
            else:
                ok, total, passed, failed, skipped, msg = parse_json_test_report(results_file)

            res.total_count = total
            res.passed_count = passed
            res.failed_count = failed
            res.skipped_count = skipped
            rel_result = results_file.relative_to(repo_root).as_posix()
            if rel_result not in res.evidence_paths:
                res.evidence_paths.append(rel_result)

            if not ok or res.exit_code != 0:
                res.status = "FAIL"
                res.exit_code = res.exit_code or 1
                res.error_message = msg or res.error_message
            else:
                res.status = "PASS"
        elif res.status == "PASS":
            res.details["result_mode"] = "exit_code_only"
            output = re.sub(r"\x1b\[[0-9;]*m", "", log_path.read_text(encoding="utf-8"))
            counts = re.findall(
                r"(?im)^[ \t]*(?:Tests:?[ \t]+|test result: ok\.[ \t]+|[= ]*)(\d{1,12}) passed\b", output
            )
            counts.extend(re.findall(r"(?im)^[#ℹ] pass (\d{1,12})$", output))
            counts.extend(re.findall(r"(?m)^Ran (\d{1,12}) tests? in ", output))
            counts.extend(re.findall(r"(?m)^OK \((\d{1,12}) tests?,", output))
            counts.extend("1" for _ in re.finditer(r"(?m)^--- PASS: Test", output))
            res.passed_count = res.total_count = sum(map(int, counts))
            if re.search(
                r"(?im)\b[1-9]\d* (?:failed|skipped|ignored|errors?)\b|^[#ℹ] (?:fail|skipped|cancelled|todo) [1-9]"
                r"|^--- SKIP: |^OK \(.*skipped=[1-9]", output,
            ):
                res.status = "FAIL"
                res.exit_code = 1
                res.error_message = "テストログに失敗またはスキップが含まれます。"
            elif self.profile.gates.fail_on_zero_tests and not res.total_count:
                res.status = "FAIL"
                res.exit_code = 1
                res.error_message = "合格テストが0件、または件数を確認できません。JUnit、NUnit、JSON の結果を設定してください。"
        return res


class GenericCommandBuildRunner:
    """汎用 BuildRunner。"""

    def __init__(self, profile: ProjectProfile) -> None:
        self.profile = profile

    def run_build(self, repo_root: Path, output_dir: Path) -> AdapterResult:
        return run_safe_command(
            repo_root,
            self.profile.commands.build,
            adapter_type="BuildRunner",
            adapter_name="generic-command",
            log_path=output_dir / "build.log",
            timeout_seconds=self.profile.timeouts.build_seconds,
            profile=self.profile,
        )


class GenericCommandStaticAnalyzer:
    """汎用 StaticAnalyzer。"""

    def __init__(self, profile: ProjectProfile) -> None:
        self.profile = profile

    def run_static_analysis(self, repo_root: Path, output_dir: Path) -> AdapterResult:
        return run_safe_command(
            repo_root,
            self.profile.commands.static_analysis,
            adapter_type="StaticAnalyzer",
            adapter_name="generic-command",
            log_path=output_dir / "static-analysis.log",
            timeout_seconds=self.profile.timeouts.command_seconds,
            profile=self.profile,
        )


class GenericCommandCodeQualityAnalyzer:
    """リファクタリング前後の品質指標計測用汎用 CodeQualityAnalyzer。"""

    def __init__(self, profile: ProjectProfile) -> None:
        self.profile = profile

    def measure_quality(self, repo_root: Path, output_dir: Path) -> AdapterResult:
        if self.profile.commands.code_quality:
            return run_safe_command(
                repo_root,
                self.profile.commands.code_quality,
                adapter_type="CodeQualityAnalyzer",
                adapter_name="generic-command",
                log_path=output_dir / "code-quality.log",
                timeout_seconds=self.profile.timeouts.command_seconds,
                profile=self.profile,
            )
        # コマンド未設定時は技術非依存の基本メトリクス（ソースファイル数・行数・最大ファイル行数）を計測
        started = time.perf_counter()
        file_count = 0
        total_lines = 0
        max_lines = 0
        max_file = ""
        for src_root in self.profile.paths.source_roots:
            base = repo_root / src_root
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                if not path.is_file() or path.is_symlink():
                    continue
                try:
                    raw = path.read_bytes()
                except OSError:
                    continue
                if b"\x00" in raw:
                    continue
                line_cnt = len(raw.splitlines())
                file_count += 1
                total_lines += line_cnt
                if line_cnt > max_lines:
                    max_lines = line_cnt
                    max_file = path.relative_to(repo_root).as_posix()

        metrics_path = output_dir / "code-quality-baseline.json"
        metrics_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "source_files": file_count,
            "total_lines": total_lines,
            "max_file_lines": max_lines,
            "largest_file": max_file,
        }
        metrics_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
        rel = (
            metrics_path.relative_to(repo_root).as_posix()
            if metrics_path.resolve().is_relative_to(repo_root.resolve())
            else str(metrics_path)
        )
        return AdapterResult(
            adapter_type="CodeQualityAnalyzer",
            adapter_name="builtin-line-metrics",
            status="PASS",
            duration_seconds=round(time.perf_counter() - started, 3),
            evidence_paths=[rel],
            details=payload,
        )


class GenericCommandAcceptanceDriver:
    """CLI / API 検収用の汎用 AcceptanceDriver（デスクトップ入力を奪わない）。"""

    def __init__(self, profile: ProjectProfile) -> None:
        self.profile = profile

    def execute_check(self, repo_root: Path, command_or_target: list[str], output_dir: Path) -> AdapterResult:
        return run_safe_command(
            repo_root,
            command_or_target,
            adapter_type="AcceptanceDriver",
            adapter_name="generic-command",
            log_path=output_dir / "acceptance-exec.log",
            timeout_seconds=self.profile.timeouts.command_seconds,
            profile=self.profile,
        )
