---
name: change-approval-batch
description: 仕様・テスト・正式スクリーンショット等の保護対象を変更する前に、調査結果を単一の一括承認要求へ集約し、人間の明示承認を取得して範囲を固定するときに使う。
---

# Change Approval Batch

## 目的
仕様・既存テスト・新規テスト・削除テスト・正式スクリーンショット・品質ゲートに関する変更案を、開発開始時の調査後に一度にまとめて提示し、人間の明示承認を取得する。

## 手順
1. 変更前に既存仕様・既存テスト・契約・画面仕様を読み取り専用で調査する（この段階では保護対象を編集しない）。
2. `guarded-harness approval attribution` を実行し、`git config --get user.name` の実測値を取得する（未設定時は推測補完せず停止する）。
3. 変更案を JSON に保存する。仕様は `spec_changes`、テストは `test_changes` に対象ごとの ID・path・operation・変更前後・理由を記入する。新規の変更 ID で `guarded-harness approval snapshot --change-id <ID> --proposal-json <提案JSON>` を実行し、表示された approval.json を読み戻して pending_approval と対象一覧を確認する。既存承認を上書きしない。
4. `.harness/templates/batch-approval-request.md` に従い、以下を漏らさずチャットでユーザーに提示し「この範囲で変更してよいですか？」と質問して回答を待つ。未回答・拒否時は編集も承認記録の確定もしない。
   - 仕様変更（対象・変更前・変更後・理由・影響範囲・維持する仕様）
   - 既存テスト変更（現在の検証仕様・条件/期待値の前後・変更理由・失われる検証能力）
   - 新規テスト（関連仕様・確認内容・入力/前提・期待結果・テスト種類）
   - 削除テスト（現在の検証内容・削除理由・代替テスト・回帰リスク）
   - スクリーンショット更新（対象画面・表示パターン・想定される画面変更）
5. 最初の依頼は承認に含めない。チャットで明示承認を受けたら `guarded-harness approval approve --change-id <ID> --approver "<承認者>" --source human_chat_explicit --note "<承認回答>"` で記録する。部分承認は許可された各パスだけを --partial-path で指定する。承認者名は推測しない。人間が CLI で直接承認する場合は対話確認に本人が回答する。
6. 承認した仕様書・テストを実際に編集・保存し、読み戻して期待内容を確認する。`guarded-harness approval check --change-id <ID> --require-applied` を実行する。未反映・検証失敗時は完了扱いにしない。完了報告に承認記録の保存先と変更ファイルを含める。範囲外の変更が必要な場合は停止して新たな変更案を提示し、追加承認を待つ。
