---
name: protected-change-validation
description: 保護対象変更の承認整合性、テスト劣化、品質ゲート緩和、危険操作、ガード改変を機械的に検証するときに使う。
---

# Protected Change Validation

## 手順
1. `guarded-harness approval check` を実行し、未承認変更・承認範囲外変更・承認レコード改ざん・テスト無効化/アサーション削除・品質ゲート緩和がないことを確認する。
2. `guarded-harness sync --check` を実行し、スキル同期ドリフトおよび SHA-256 整合性マニフェストの不一致がないことを確認する。
3. 完了前は必ず `guarded-harness validate --strict --change-id <ID>` を実行し、終了コード 0 と対応する validation.json の合格を確認する。実行後にファイルを編集した場合は再検証する。
4. 違反が検出された場合は自己承認やゲート緩和を行わず、未承認変更を差し戻すか追加承認を取得する。
