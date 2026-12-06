---
name: spec-traceability
description: 仕様ID・チェックID・画面・DB/API契約・実装根拠・テスト実装・テスト実行結果の対応関係を集計・検証するときに使う。
---

# Spec Traceability

## 手順
1. 正本（`openspec/specs/`）のみに参照関係を記載し、画面仕様や他文書へ両方向の手動重複管理を行わない。
2. `guarded-harness trace --strict` を実行し、以下を確認する：
   - 重複ID・リンク切れ・存在しないID参照が 0 件であること
   - テストが 1 件紐付いているだけで仕様全体検証済みとみなさず、各 `CHK-XXX` 単位の未検証数（`unverified_checks`）が 0 であること
   - テスト品質監査（空テスト・アサーション欠如・skip/ignore）の指摘が 0 件であること
3. 未検証仕様や未検証チェックが残る場合は、承認を経てテストを追加し実行結果を最新化する。
