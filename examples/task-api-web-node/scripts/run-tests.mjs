/**
 * Node.js テストランナー（JSON 結果出力）。
 *
 * @file examples/task-api-web-node/scripts/run-tests.mjs
 * @description tests/tasks.test.mjs を実行し、guarded-ai-dev-harness が厳格検証できる
 *     JSON 形式レポートを artifacts/test-results/node-tests.json へ出力する。
 */

import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { testCases } from "../tests/tasks.test.mjs";

const cases = [];
let passed = 0;
let failed = 0;

for (const tc of testCases) {
  try {
    tc.run();
    passed += 1;
    cases.push({ name: tc.name, status: "Passed" });
  } catch (err) {
    failed += 1;
    cases.push({ name: tc.name, status: "Failed", error: String(err) });
  }
}

const outPath = resolve("artifacts/test-results/node-tests.json");
mkdirSync(dirname(outPath), { recursive: true });
writeFileSync(
  outPath,
  JSON.stringify({ total: cases.length, passed, failed, skipped: 0, cases }, null, 2) + "\n",
  "utf-8",
);

console.log(`Node tests completed: total=${cases.length}, passed=${passed}, failed=${failed}`);
process.exit(failed === 0 ? 0 : 1);
