---
name: adversarial-review
description: 実装者と独立した視点で仕様・実装・テスト・承認記録・品質ゲート証跡を批判的に監査し、ValidationVerdict を発行するときに使う。
---

# Adversarial Review

## 手順
1. 実装者（Developer）とは分離されたコンテキスト（独立サブエージェント、または未対応ツールでは別セッション）で起動する。
2. `git diff`、`openspec/changes/<change-id>/approval.json`、`artifacts/reports/review-diff.md`、テスト実行結果、品質ゲート証跡を突き合わせる。
3. 以下の観点でブロッキング指摘の有無を検査する：
   - 未承認または承認範囲外の仕様・契約・テスト・画像・ガード変更
   - 実装都合によるテスト期待値緩和、アサーション削除、スキップ追加
   - チェック仕様・判断表・フローチャート・DB/API契約・実装の矛盾
   - バックエンド権限・テナント分離漏れ、異常時の副作用
4. `artifacts/verdicts/<change-id>.json` に `ValidationVerdict` を出力する（`reviewer_id != developer_id`、`SKIPPED` 禁止、証跡パス必須）。
5. ブロッキング指摘が 1 件でも残る場合は `FAIL` とし Developer へ差し戻す。
