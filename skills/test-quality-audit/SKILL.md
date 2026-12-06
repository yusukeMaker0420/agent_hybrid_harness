---
name: test-quality-audit
description: テストコードの品質（空テスト、アサーション欠如、過度なモック、期待値緩和、無効化/skip放置）を監査するときに使う。
---

# Test Quality Audit

## 手順
1. `guarded-harness trace` および `guarded-harness approval check` を実行し、空テスト・アサーション欠如・skip/ignore・アサーション削減・弱いアサーションの機械検出結果を確認する。
2. DB や API を扱うテストで、実際の保存・更新・取得・異常系ロールバックがモックだけで置き換えられていないか確認する。
3. 既存E2Eを参考にする場合も、正式な期待結果が承認済み仕様に基づいているか確認する。
4. 形骸化したテストを検出した場合は Developer / Test Agent へ差し戻す。
