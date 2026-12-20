"""仕様整合性・トレーサビリティ・データ契約・画像比較テストスイート。

@file tests/test_spec_and_traceability.py
@description ID重複、リンク切れ、存在しない参照、根拠切れ、サンプル混入、
    OpenAPI/SQLite 契約不整合、破壊的SQL検出、多言語テスト品質監査、
    CHK単位未検証判定、およびPNG画像比較を検証する。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from PIL import Image

from harness.validation.contract_validator import run_contract_checks
from harness.validation.spec_validator import check_specs
from harness.validation.traceability import compute_traceability
from harness.validation.visual_validator import compare_png_images, evaluate_visual_applicability


def _make_base_project(tmp_path: Path, *, has_ui: bool = False) -> Path:
    root = tmp_path / "proj"
    root.mkdir(parents=True, exist_ok=True)
    (root / "harness.yaml").write_text(
        f"""schema_version: 1
project:
  name: spec-test-proj
  type: cli
  languages: [python]
  has_ui: {"true" if has_ui else "false"}
paths:
  source_roots: [src]
  test_roots: [tests]
commands:
  test_results_path: artifacts/test-results/results.json
""",
        encoding="utf-8",
    )
    (root / "src").mkdir()
    (root / "src" / "core.py").write_text("def calc(x):\n    return x * 2\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "docs" / "specs" / "calc").mkdir(parents=True)
    return root


def test_spec_check_detects_duplicates_broken_links_and_unknown_refs(tmp_path: Path) -> None:
    """ID重複・リンク切れ・存在しないCHK参照・サンプル混入・根拠切れを検出すること。"""
    root = _make_base_project(tmp_path)
    (root / "docs" / "specs" / "calc" / "spec.md").write_text(
        """---
feature_id: FEAT-001
spec_id: SPEC-001
title: 計算機能
status: approved
evidence:
  - src/missing.py:99
tests:
  - test_calc::test_ok
related_specs:
  - SPEC-999
is_sample: true
---
# SPEC-001

[壊れたリンク](missing-file.md)

```mermaid
flowchart TD
    A --> B["CHK-999: 未定義チェック"]
```

## チェック仕様一覧

| チェックID | 名称 | 関連テストID |
|---|---|---|
| `CHK-001` | 正常確認 | `test_calc::test_ok` |
| `CHK-001` | 重複チェック | `test_calc::test_ok` |

## 判断表

| ルール | 条件 | 関連チェックID |
|---|---|---|
| R1 | 正常 | `CHK-888` |

### Requirement: 計算
計算する。

#### Scenario: 正常
- **WHEN** 入力
- **THEN** 出力
""",
        encoding="utf-8",
    )

    rep, _ = check_specs(root, run_openspec_cli=False)
    assert not rep.passed
    codes = {i.code for i in rep.issues}
    assert "SAMPLE_IN_OFFICIAL_SPECS" in codes
    assert "BROKEN_EVIDENCE" in codes
    assert "DUPLICATE_CHECK_ID" in codes
    assert "UNKNOWN_CHECK_REF_IN_FLOWCHART" in codes
    assert "UNKNOWN_CHECK_REF_IN_DECISION_TABLE" in codes
    assert "BROKEN_DOC_LINK" in codes
    assert "BROKEN_RELATED_SPEC" in codes


def test_traceability_detects_unverified_checks_and_multilang_bad_tests(tmp_path: Path) -> None:
    """テスト1件紐付けだけで全CHK検証済みとせず、空テスト・skip・アサーション欠如を検出すること。"""
    root = _make_base_project(tmp_path)
    (root / "docs" / "specs" / "calc" / "spec.md").write_text(
        """---
feature_id: FEAT-001
spec_id: SPEC-001
title: 計算機能
status: approved
evidence:
  - src/core.py:1
tests:
  - test_calc::test_ok
---
# SPEC-001

## チェック仕様一覧

| チェックID | 名称 | 関連テストID |
|---|---|---|
| `CHK-001` | 正常確認 | `test_calc::test_ok` |
| `CHK-002` | 境界値確認 | `test_calc::test_missing` |

### Requirement: 計算
計算する。

#### Scenario: 正常
- **WHEN** 2 を渡す
- **THEN** 4 を返す
""",
        encoding="utf-8",
    )
    (root / "tests" / "test_calc.py").write_text(
        """def test_ok():
    assert 2 * 2 == 4

def test_empty():
    pass

def test_no_assert():
    x = 1 + 1
    return x
""",
        encoding="utf-8",
    )
    (root / "tests" / "sample.test.js").write_text(
        """it.skip('skipped js test', () => { expect(1).toBe(1); });
test('empty js test', () => {});
""",
        encoding="utf-8",
    )
    res_file = root / "artifacts" / "test-results" / "results.json"
    res_file.parent.mkdir(parents=True)
    res_file.write_text(
        json.dumps({"total": 1, "passed": 1, "failed": 0, "cases": [{"name": "test_calc::test_ok", "status": "Passed"}]}),
        encoding="utf-8",
    )

    trace = compute_traceability(root)
    assert trace.unverified_count == 1
    assert trace.unverified_checks_count == 1
    assert trace.spec_entries[0].unverified_checks == ["CHK-002"]
    audit_codes = {i.code for i in trace.test_audit_issues}
    assert {"EMPTY_TEST", "NO_ASSERTION", "SKIPPED_TEST"} <= audit_codes


def test_contract_checks_sqlite_openapi_and_non_db_not_applicable(tmp_path: Path) -> None:
    """DBなしプロジェクトでは NOT_APPLICABLE、契約ありでは項目一致 PASS・不一致 FAIL・破壊的SQL BLOCKED になること。"""
    no_db = _make_base_project(tmp_path / "nodb")
    res_na = run_contract_checks(no_db, [])
    assert res_na[0][1] == "NOT_APPLICABLE"

    root = _make_base_project(tmp_path / "withdb")
    (root / "docs" / "contracts").mkdir(parents=True)
    (root / "db" / "migrations").mkdir(parents=True)

    # SQLite DB 作成
    db_path = root / "db" / "app.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0)")
    conn.commit()
    conn.close()

    # OpenAPI スキーマ作成
    (root / "docs" / "contracts" / "openapi.yaml").write_text(
        """openapi: 3.0.3
components:
  schemas:
    TaskInput:
      type: object
      required: [title]
      properties:
        title:
          type: string
        done:
          type: integer
          default: 0
""",
        encoding="utf-8",
    )
    (root / "docs" / "contracts" / "data-mapping.yaml").write_text(
        """schema_version: 1
operations:
  - operation: create-task
    source:
      path: docs/contracts/openapi.yaml
      schema_name: TaskInput
    target:
      path: db/app.sqlite3
      table: tasks
    fields:
      title: title
      done: done
""",
        encoding="utf-8",
    )

    # id は PRIMARY KEY (required) だが mapping に未定義なので FAIL を検出する
    findings = run_contract_checks(root, ["docs/contracts/openapi.yaml"])
    assert any(status == "FAIL" and "必須項目の対応元未定義: id" in msg for _, status, msg, _ in findings)

    # 破壊的マイグレーション検出
    (root / "db" / "migrations" / "002_drop.sql").write_text("DROP TABLE tasks;\n", encoding="utf-8")
    findings2 = run_contract_checks(root, ["db/migrations/002_drop.sql"])
    assert any(status == "BLOCKED" and "破壊的マイグレーション" in msg for _, status, msg, _ in findings2)


def test_visual_comparison_and_no_ui_not_applicable(tmp_path: Path) -> None:
    """PNG完全一致 PASS、ピクセル差分 FAIL＋差分画像出力、UIなしプロジェクト NOT_APPLICABLE を確認する。"""
    no_ui = _make_base_project(tmp_path / "cli", has_ui=False)
    vis_na = evaluate_visual_applicability(no_ui)
    assert vis_na is not None and vis_na.status == "NOT_APPLICABLE"

    base = tmp_path / "base.png"
    same = tmp_path / "same.png"
    diff_cand = tmp_path / "cand.png"
    diff_out = tmp_path / "diff.png"

    img1 = Image.new("RGBA", (32, 32), (10, 20, 30, 255))
    img1.save(base, "PNG")
    img1.save(same, "PNG")

    img2 = Image.new("RGBA", (32, 32), (10, 20, 30, 255))
    img2.putpixel((5, 5), (255, 0, 0, 255))
    img2.save(diff_cand, "PNG")

    r_pass = compare_png_images(base, same, diff_out, expected_size=(32, 32))
    assert r_pass.status == "PASS"
    assert r_pass.changed_pixels == 0

    r_fail = compare_png_images(base, diff_cand, diff_out, expected_size=(32, 32))
    assert r_fail.status == "FAIL"
    assert r_fail.changed_pixels == 1
    assert diff_out.is_file()
