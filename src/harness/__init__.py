"""guarded-ai-dev-harness パッケージルート。

@file src/harness/__init__.py
@description 特定のゲームエンジン・言語・フレームワークに依存しない、
    ガード付き自律AI開発ハーネスの公開メタデータを提供する。
"""

from __future__ import annotations

__all__ = ["__version__", "HARNESS_NAME"]

HARNESS_NAME = "guarded-ai-dev-harness"
__version__ = "0.1.0"
