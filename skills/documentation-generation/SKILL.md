---
name: documentation-generation
description: 承認済み仕様・画面仕様・関連資料・テスト結果から仕様ポータル（MkDocs Material + Mermaid）を決定的に生成・更新するときに使う。
---

# Documentation Generation

## 手順
1. 承認済み変更内容を正式仕様（`openspec/specs/`）・画面仕様（UIあり時のみ）・変更担当者メタデータへ反映する（未承認仕様の書き戻し禁止）。
2. `guarded-harness spec-check` で ID・リンク・根拠・契約の整合性を確認する。
3. `guarded-harness docs-build` を実行して仕様ポータルを決定的に生成する（`artifacts/portal-src/` や `site/` は直接編集しない）。
4. 確認が必要な場合は `guarded-harness docs-serve` でローカル閲覧する。
