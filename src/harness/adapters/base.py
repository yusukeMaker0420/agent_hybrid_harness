"""技術アダプター共通プロトコル定義（要件28）。

@file src/harness/adapters/base.py
@description テスト実行、ビルド、静的解析、アプリ起動、スクリーンショット取得、
    スキーマ検査、契約検証、検収操作、コード品質計測の9つの技術固有インターフェースを
    Protocol として定義する。

Why:
    Core（承認・工程・品質ゲート・トレーサビリティ）が Unity / React / Laravel / Go 等の
    個別SDKやランナーへ直接依存しないようにし、任意スタックを差し替え可能にするため。
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from harness.core.models import AdapterResult


@runtime_checkable
class TestRunner(Protocol):
    """テスト実行アダプターインターフェース。"""

    def run_tests(self, repo_root: Path, output_dir: Path) -> AdapterResult: ...


@runtime_checkable
class BuildRunner(Protocol):
    """ビルド実行アダプターインターフェース。"""

    def run_build(self, repo_root: Path, output_dir: Path) -> AdapterResult: ...


@runtime_checkable
class StaticAnalyzer(Protocol):
    """静的解析・Linter アダプターインターフェース。"""

    def run_static_analysis(self, repo_root: Path, output_dir: Path) -> AdapterResult: ...


@runtime_checkable
class ApplicationLauncher(Protocol):
    """アプリケーション起動・疎通確認アダプターインターフェース。"""

    def launch(self, repo_root: Path, output_dir: Path) -> AdapterResult: ...


@runtime_checkable
class ScreenshotProvider(Protocol):
    """スクリーンショット撮影アダプターインターフェース。"""

    def capture(self, repo_root: Path, output_dir: Path, case_id: str | None = None) -> AdapterResult: ...


@runtime_checkable
class SchemaInspector(Protocol):
    """DB・データスキーマ取得アダプターインターフェース。"""

    def inspect_schema(self, repo_root: Path, output_dir: Path) -> AdapterResult: ...


@runtime_checkable
class ContractValidator(Protocol):
    """API・データ契約検証アダプターインターフェース。"""

    def validate_contracts(self, repo_root: Path, changed_paths: list[str]) -> AdapterResult: ...


@runtime_checkable
class AcceptanceDriver(Protocol):
    """AI検収時の実操作アダプターインターフェース（CLI / API / Web / GUI）。"""

    def execute_check(self, repo_root: Path, command_or_target: list[str], output_dir: Path) -> AdapterResult: ...


@runtime_checkable
class CodeQualityAnalyzer(Protocol):
    """リファクタリング前後のコード品質ベースライン計測アダプターインターフェース。"""

    def measure_quality(self, repo_root: Path, output_dir: Path) -> AdapterResult: ...
