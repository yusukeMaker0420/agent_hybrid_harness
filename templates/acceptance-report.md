# AI検収レポート

- **変更ID**: `<change-id>`
- **検収担当 (`acceptance_agent_id`)**: `acceptance-agent`（実装者 `developer` と分離）
- **検収手段**: `cli` / `api` / `web_browser` / `gui_app` / `game`
- **総合判定**: `PASS` / `FAIL` / `BLOCKED` / `NOT_RUN`

## 受け入れ条件別 検収結果

| 仕様ID / チェックID | 検証手順 | 期待結果 | 実際の結果 | 判定 | 検証証拠 | 残存リスク |
|---|---|---|---|---|---|---|
| `SPEC-001 / CHK-001` | 正常系コマンド・操作を実行 | 期待出力と終了コード0 | 実測結果 | `PASS` | `artifacts/...` | なし |
| `SPEC-001 / CHK-002` | 異常系・境界値入力を実行 | 副作用なくエラー返却 | 実測結果 | `PASS` | `artifacts/...` | なし |

## 探索的テスト・不具合報告
- 発見した不具合: なし（発見時は再現手順とログを添えて Developer へ差し戻し、再現可能なものは回帰テスト化を提案）
