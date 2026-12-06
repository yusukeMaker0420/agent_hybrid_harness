/**
 * タスク管理 REST API & 画面配信サーバー（Node.js + SQLite サンプル）。
 *
 * @file examples/task-api-web-node/src/server.mjs
 * @description Core の言語非依存性および UI・API・DB 契約検証を実証する合成サンプル。
 *     SPEC-001（CHK-001〜CHK-003）と OpenAPI / SQLite 契約に従ってタスクを作成・取得する。
 */

import http from "node:http";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";

export function initDatabase(dbPath) {
  const db = new DatabaseSync(dbPath);
  db.exec(`
    CREATE TABLE IF NOT EXISTS tasks (
      title TEXT NOT NULL,
      priority INTEGER NOT NULL DEFAULT 1,
      status TEXT NOT NULL DEFAULT 'open'
    );
  `);
  return db;
}

export function validateTaskInput(payload) {
  if (!payload || typeof payload.title !== "string" || payload.title.trim().length === 0) {
    return { ok: false, code: "CHK-001", message: "title is required" };
  }
  if (payload.title.length > 100) {
    return { ok: false, code: "CHK-002", message: "title must be <= 100 characters" };
  }
  const priority = payload.priority ?? 1;
  if (!Number.isInteger(priority) || priority < 1 || priority > 5) {
    return { ok: false, code: "CHK-003", message: "priority must be an integer between 1 and 5" };
  }
  return {
    ok: true,
    value: {
      title: payload.title.trim(),
      priority,
      status: payload.status ?? "open",
    },
  };
}

export function createTask(db, payload) {
  const checked = validateTaskInput(payload);
  if (!checked.ok) {
    return checked;
  }
  const stmt = db.prepare("INSERT INTO tasks (title, priority, status) VALUES (?, ?, ?)");
  stmt.run(checked.value.title, checked.value.priority, checked.value.status);
  return { ok: true, data: checked.value };
}

export function listTasks(db) {
  return db.prepare("SELECT title, priority, status FROM tasks ORDER BY priority DESC").all();
}

export function createAppServer(db, indexHtmlPath) {
  return http.createServer((req, res) => {
    if (req.method === "GET" && req.url === "/") {
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
      res.end(readFileSync(indexHtmlPath, "utf-8"));
      return;
    }
    if (req.method === "GET" && req.url === "/api/tasks") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ items: listTasks(db) }));
      return;
    }
    if (req.method === "POST" && req.url === "/api/tasks") {
      let body = "";
      req.on("data", (chunk) => (body += chunk));
      req.on("end", () => {
        try {
          const parsed = JSON.parse(body || "{}");
          const result = createTask(db, parsed);
          if (!result.ok) {
            res.writeHead(400, { "Content-Type": "application/json" });
            res.end(JSON.stringify(result));
            return;
          }
          res.writeHead(201, { "Content-Type": "application/json" });
          res.end(JSON.stringify(result.data));
        } catch {
          res.writeHead(400, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ ok: false, code: "INVALID_JSON" }));
        }
      });
      return;
    }
    res.writeHead(404, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ error: "not_found" }));
  });
}
