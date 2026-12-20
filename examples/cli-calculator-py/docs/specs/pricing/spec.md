---
feature_id: FEAT-001
spec_id: SPEC-001
title: 価格・割引・消費税計算仕様
status: approved
owner: sample-maintainer
evidence:
  - src/pricing.py:16
tests:
  - test_pricing::test_calculate_total_normal
  - test_pricing::test_negative_amount_rejected
  - test_pricing::test_discount_bounds
  - test_pricing::test_tax_rate_allowed_values
related_specs: []
screens: []
data_models: []
api_contracts: []
external_integrations: []
is_sample: false
---

# FEAT-001 / SPEC-001: 価格・割引・消費税計算仕様

## 1. 機能の目的・業務ルール
税抜金額に対して割引率（0〜50%）と消費税率（0% / 8% / 10%）を適用し、端数切り捨てで最終支払額を算出する CLI / ライブラリ機能。UI および DB は持たない。

## 2. チェックフローチャート

```mermaid
flowchart TD
    Start(["計算開始"]) --> C1{"CHK-001: amount >= 0?"}
    C1 -- "正常" --> C2{"CHK-002: 0 <= discount <= 50?"}
    C1 -- "異常" --> E1["ValueError (CHK-001)"]
    C2 -- "正常" --> C3{"CHK-003: tax_rate in {0, 8, 10}?"}
    C2 -- "異常" --> E2["ValueError (CHK-002)"]
    C3 -- "正常" --> Ok["割引・税計算結果を返却"]
    C3 -- "異常" --> E3["ValueError (CHK-003)"]
```

## 3. チェック仕様一覧

| チェックID | 名称 | 対象項目 | 判定条件 | 優先順位 | 異常時処理 | 関連テストID |
|---|---|---|---|---|---|---|
| `CHK-001` | 金額下限チェック | `amount` | `amount >= 0` | 1 | `ValueError` 送出 | `test_pricing::test_negative_amount_rejected` |
| `CHK-002` | 割引率範囲チェック | `discount_percent` | `0 <= discount_percent <= 50` | 2 | `ValueError` 送出 | `test_pricing::test_discount_bounds` |
| `CHK-003` | 税率許容値チェック | `tax_rate_percent` | `0`, `8`, `10` のいずれか | 3 | `ValueError` 送出 | `test_pricing::test_tax_rate_allowed_values` |

## 4. 判断表（Decision Table）

| ルール | `amount >= 0` | `0..50` | `tax in {0,8,10}` | 結果 | 優先順位 | 関連チェックID |
|---|---|---|---|---|---|---|
| R1 | 真 | 真 | 真 | 計算結果 JSON を返却 | 1 | `CHK-001`, `CHK-002`, `CHK-003` |
| R2 | 偽 | - | - | エラー終了 (CHK-001) | 2 | `CHK-001` |
| R3 | 真 | 偽 | - | エラー終了 (CHK-002) | 3 | `CHK-002` |
| Else | 真 | 真 | 偽 | エラー終了 (CHK-003) | 4 | `CHK-003` |

## 5. 詳細仕様（OpenSpec Requirement / Scenario）

### Requirement: 割引と消費税を適用した合計金額計算
システムは、有効な金額・割引率・税率に対して整数切り捨てで合計金額を返さなければならない（SHALL）。

#### Scenario: 1000円に10%割引と10%消費税を適用
- **WHEN** `amount=1000, discount_percent=10, tax_rate_percent=10` を指定したとき
- **THEN** `discounted=900, tax=90, total=990` を返す
