#!/usr/bin/env sh
# guarded-ai-dev-harness pre-commit hook
# 有効化コマンド（リポジトリローカルのみ）: git config core.hooksPath .githooks
# 注意: ローカルフックは同一OSユーザー権限で回避可能なため、最終信頼境界は保護ブランチ+CIとする。

set -eu

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

if [ -x ".venv/Scripts/guarded-harness.exe" ]; then
  HARNESS_CMD=".venv/Scripts/guarded-harness.exe"
elif [ -x ".venv/bin/guarded-harness" ]; then
  HARNESS_CMD=".venv/bin/guarded-harness"
elif command -v guarded-harness >/dev/null 2>&1; then
  HARNESS_CMD="guarded-harness"
else
  echo "[guarded-harness] WARNING: guarded-harness CLI が見つかりません。仮想環境を確認してください。" >&2
  exit 1
fi

"$HARNESS_CMD" sync --check
"$HARNESS_CMD" approval check

# インデックス（ステージ済み変更）も検査し、作業ツリー側での相殺によるバイパスを検出する
if BASE=$(git rev-parse --verify HEAD 2>/dev/null); then
  STAGED_TREE=$(git write-tree)
  "$HARNESS_CMD" approval check --base "$BASE" --head "$STAGED_TREE"
fi
