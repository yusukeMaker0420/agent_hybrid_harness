/**
 * タスク管理 API + SQLite 結合テスト（Node.js テストスイート）。
 *
 * @file examples/task-api-web-node/tests/tasks.test.mjs
 * @description SPEC-001 および CHK-001〜CHK-003 を実 SQLite DB を用いて検証する。
 */

import assert from "node:assert/strict";
import { createTask, initDatabase, listTasks } from "../src/server.mjs";

export const testCases = [
  {
    name: "tasks.test::test_create_and_list_task_in_sqlite",
    run() {
      const db = initDatabase(":memory:");
      const res = createTask(db, { title: "仕様確認", priority: 3 });
      assert.equal(res.ok, true);
      const rows = listTasks(db);
      assert.equal(rows.length, 1);
      assert.equal(rows[0].title, "仕様確認");
      assert.equal(rows[0].priority, 3);
      assert.equal(rows[0].status, "open");
      db.close();
    },
  },
  {
    name: "tasks.test::test_reject_empty_title_CHK_001",
    run() {
      const db = initDatabase(":memory:");
      const res = createTask(db, { title: "   ", priority: 2 });
      assert.equal(res.ok, false);
      assert.equal(res.code, "CHK-001");
      assert.equal(listTasks(db).length, 0);
      db.close();
    },
  },
  {
    name: "tasks.test::test_reject_overlong_title_CHK_002",
    run() {
      const db = initDatabase(":memory:");
      const res = createTask(db, { title: "a".repeat(101), priority: 2 });
      assert.equal(res.ok, false);
      assert.equal(res.code, "CHK-002");
      assert.equal(listTasks(db).length, 0);
      db.close();
    },
  },
  {
    name: "tasks.test::test_reject_invalid_priority_CHK_003",
    run() {
      const db = initDatabase(":memory:");
      const res = createTask(db, { title: "正常タイトル", priority: 6 });
      assert.equal(res.ok, false);
      assert.equal(res.code, "CHK-003");
      assert.equal(listTasks(db).length, 0);
      db.close();
    },
  },
];
