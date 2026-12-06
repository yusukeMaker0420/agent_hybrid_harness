# 独立レビュー・AI検収規範 (Acceptance Rules)

- **独立性の確保**: Reviewer および Acceptance Agent は実装者（Developer）と分離し、自己承認および `SKIPPED` 判定を禁止する。独立サブエージェント未対応の AI ツールでは、別セッションのレビュー工程および保護ブランチ上の人間 PR レビューで補完する。
- **AI検収の証拠主義**: 各受け入れ条件について仕様ID・検証手順・期待結果・実際の結果・`PASS/FAIL/BLOCKED/NOT_RUN`・検証証拠・残存リスクを記録する。AI の主観的な成功報告だけで機械テスト不合格を代替しない。
- **合格基準の不変性**: Acceptance Agent は正式仕様・実装・テスト期待値・品質ゲートを変更しない。不具合は Developer へ戻して修復後に再検収する。
- **必須品質ゲート**: 完了前に `guarded-harness validate --strict` を通過させる。
