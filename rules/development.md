# 開発規範 (Development Rules)

- **現行コード無条件信頼の禁止**: 正式仕様（`openspec/specs/`）とコードが食い違う場合、安易にコード側を正とみなさない。
- **既存OSS・正本の優先**: OpenSpec / Superpowers / SpecShip / Reverse Spec Flow で対応可能な工程に重複スキルや別フォルダの計画書を作らず、変更案は `openspec/changes/<change-id>/` に統合する。
- **最小実装と変更範囲厳守**: 依頼範囲外の既存コード・設定を無断リファクタリングしない。
- **修復上限と状態保存**: 同一問題の修復回数および全体修復回数（`max_repair_cycles`）の上限を超えた場合は、状態を保存して停止し人間へエスカレーションする。
- **スキル単一正本と同期**: スキル正本は `.agents/skills/<name>/SKILL.md` のみとし、変更後は必ず `guarded-harness sync` を実行する。
- **未確定仕様の推測禁止**: `UNKNOWN` や `pending_confirmation` の仕様を推測で補完して実装しない。
