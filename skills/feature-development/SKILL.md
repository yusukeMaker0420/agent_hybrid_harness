---
name: feature-development
description: 承認済み仕様とテストに基づいて新機能を仕様駆動・テスト駆動で安全に実装するときに使う。
---

# Feature Development

## 手順
1. 承認済み仕様（`openspec/changes/<change-id>/` および `approval.json`）と `tasks.md` を確認する。
2. テスト先行（RED確認）が完了していることを確認する（Superpowers の `test-driven-development` が導入済みの場合はそれを併用する）。
3. 承認済み仕様とテストを満たす最小限で保守性の高い実装を行う。依頼範囲外の無断リファクタリングは行わない。
4. 実装中に承認範囲外の仕様・契約・テスト変更が必要と判明した場合は作業を止め、Orchestrator を通じて追加承認を求める。
5. 高速テスト・関連結合テストがすべて GREEN であることを確認してから独立レビューへ引き渡す。
