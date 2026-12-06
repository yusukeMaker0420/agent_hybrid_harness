---
name: spec-review
description: 画面仕様書・チェック仕様書・DB/API連携仕様書の作成、矛盾検出、根拠確認、受け入れ条件の厳格化を行うときに使う。
---

# Spec Review

## 手順
1. 正式仕様の 2 区分（UIあり時の画面仕様書 `docs/screens/scr-XXX.md`、業務ルール・チェック・DB/APIを集約するチェック仕様書 `openspec/specs/<capability>/spec.md`）の責務分離を確認する。
2. チェック仕様の 18 観点（必須・型・範囲・重複・存在・整合性・権限・状態・複合条件・前後条件・外部連携・例外・タイムアウト・二重処理防止等）を調査し、不在箇所は「チェックなし」「UNKNOWN」「実装漏れ候補」を区別する。
3. Mermaid フローチャート・判断表・チェック仕様一覧の `CHK-XXX` 参照が矛盾していないか確認する。
4. `guarded-harness spec-check` を実行し、ID重複・リンク切れ・根拠(`path:line`)切れ・OpenAPI契約不一致がないことを機械検証する。
