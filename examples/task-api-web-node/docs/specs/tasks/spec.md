---
feature_id: FEAT-001
spec_id: SPEC-001
title: タスク登録・一覧取得仕様
status: approved
owner: sample-maintainer
evidence:
  - src/server.mjs:25
tests:
  - tasks.test::test_create_and_list_task_in_sqlite
  - tasks.test::test_reject_empty_title_CHK_001
  - tasks.test::test_reject_overlong_title_CHK_002
  - tasks.test::test_reject_invalid_priority_CHK_003
related_specs: []
screens:
  - SCR-001
data_models:
  - tasks
api_contracts:
  - docs/contracts/openapi.yaml
external_integrations: []
is_sample: false
---

# FEAT-001 / SPEC-001: タスク登録・一覧取得仕様

## 1. 機能の目的・業務ルール
Web画面および REST API からタスクを登録・一覧取得し、SQLite へ永続化する。異常入力時は DB へ書き込まない（副作用なし）。

## 2. チェックフローチャート

```mermaid
flowchart TD
    Start(["POST /api/tasks"]) --> C1{"CHK-001: title 非空か？"}
    C1 -- "正常" --> C2{"CHK-002: title <= 100文字か？"}
    C1 -- "異常" --> E1["400 CHK-001（DB保存なし）"]
    C2 -- "正常" --> C3{"CHK-003: priority 1..5整数か？"}
    C2 -- "異常" --> E2["400 CHK-002（DB保存なし）"]
    C3 -- "正常" --> Save["SQLite tasks テーブルへ保存 (201)"]
    C3 -- "異常" --> E3["400 CHK-003（DB保存なし）"]
```

## 3. チェック仕様一覧

| チェックID | 名称 | 対象項目 | 判定条件 | 優先順位 | 異常時処理 | 関連テストID |
|---|---|---|---|---|---|---|
| `CHK-001` | タイトル必須チェック | `SCR-001: #task-title` (`title`) | トリム後1文字以上 | 1 | 400 返却・DB未保存 | `tasks.test::test_reject_empty_title_CHK_001` |
| `CHK-002` | タイトル文字数チェック | `title` | 100文字以内 | 2 | 400 返却・DB未保存 | `tasks.test::test_reject_overlong_title_CHK_002` |
| `CHK-003` | 優先度範囲チェック | `SCR-001: #task-priority` (`priority`) | 整数 1〜5 | 3 | 400 返却・DB未保存 | `tasks.test::test_reject_invalid_priority_CHK_003` |

## 4. 判断表（Decision Table）

| ルール | title 非空 | <=100文字 | priority 1..5 | 判定 | 関連チェックID |
|---|---|---|---|---|---|
| R1 | 真 | 真 | 真 | 201 登録成功 | `CHK-001`, `CHK-002`, `CHK-003` |
| R2 | 偽 | - | - | 400 拒否 | `CHK-001` |
| R3 | 真 | 偽 | - | 400 拒否 | `CHK-002` |
| Else | 真 | 真 | 偽 | 400 拒否 | `CHK-003` |

## 5. データ仕様・API仕様

### 5.1 データ項目一覧（`DATA-XXX`）

| データID | 論理名 | 物理名 | データ型 | 必須/NULL | 既定値 | 保存先 |
|---|---|---|---|---|---|---|
| `DATA-001` | タスクタイトル | `title` | `string` | 必須 / 不可 | - | `tasks.title` |
| `DATA-002` | 優先度 | `priority` | `integer` | 任意 / 不可 | `1` | `tasks.priority` |
| `DATA-003` | 状態 | `status` | `string` | 任意 / 不可 | `open` | `tasks.status` |

### 5.2 API仕様（`API-XXX`）

| API ID | APIの目的 | エンドポイント | メソッド | 契約正本 | 結果 |
|---|---|---|---|---|---|
| `API-001` | タスク一覧取得 | `/api/tasks` | `GET` | `docs/contracts/openapi.yaml` | 200 JSON |
| `API-002` | タスク新規作成 | `/api/tasks` | `POST` | `docs/contracts/openapi.yaml` | 201 / 400 |

## 6. 詳細仕様（OpenSpec Requirement / Scenario）

### Requirement: タスクの検証とSQLite保存
システムは、入力チェックを通過したタスクを `tasks` テーブルへ永続化し、異常入力時は保存を行わずに拒否しなければならない（SHALL）。

#### Scenario: 有効なタスクの登録
- **WHEN** `title="仕様確認", priority=3` で登録を実行したとき
- **THEN** SQLite `tasks` テーブルに 1 件保存され `status="open"` が設定される

## 7. 関連画面
- [`SCR-001`](../../screens/scr-001.md)
