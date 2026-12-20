---
name: development-router
description: 自然言語の開発依頼を解析し、FAST / STANDARD / STRICT / RECOVERY / REFACTOR のルートと必要最小限のルール・スキル・テンプレートを自動選択するときに使う。
---

# Development Router

## 目的
利用者が通常の自然言語で依頼するだけで、適切な開発ワークフローと段階的コンテキスト（Progressive Disclosure）を選択する。

## 手順
1. リポジトリルートで `guarded-harness route --prompt "<依頼文>"`（対象ファイルが分かる場合は `--paths` も併用）を実行する。
2. 出力された `Route`（`FAST` / `STANDARD` / `STRICT` / `RECOVERY` / `REFACTOR`）と `Rules` / `Skills` / `Templates` のみを読み込む。全スキル・全仕様書を一括読み込みしない。
3. どのルートであっても以下を絶対に省略しない：
   - 保護対象（仕様・契約・テスト・正式画像・品質ゲート・ガード）の変更には人間の事前一括承認が必要。
   - 本番環境・本番DB・クラウド・IAM・破壊的Git・無断push等の危険操作を禁止。
4. ロジック変更や保護対象変更が途中で必要と判明した場合は、対象を `--paths` に指定して再判定する。保護対象の編集前に `change-approval-batch` を読み、提案を保存してユーザーの回答を待つ。承認後は対象を編集・保存し、実差分を検証する。
