/**
 * SCR-001 決定論的スクリーンショット撮影スクリプト（外部依存なし）。
 *
 * @file examples/task-api-web-node/scripts/capture-screenshots.mjs
 * @description public/index.html の実際のDOM要素・属性・文言を解析して RGBA PNG を
 *     artifacts/screenshots/candidates/scr-001-list.png へ出力する。
 *     UI 変更時には実際のピクセル差分が発生し、ScreenshotGuard / visual promote を実証できる。
 */

import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { deflateSync } from "node:zlib";

const WIDTH = 320;
const HEIGHT = 180;
const BASELINE_HTML_SHA256 = "58909cdcadccd2be097c87a5c2744fffa9f9ca073814af768683efbcbead0b38";

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) {
    c ^= buf[i];
    for (let k = 0; k < 8; k++) {
      c = (c >>> 1) ^ (c & 1 ? 0xedb88320 : 0);
    }
  }
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const typeBuf = Buffer.from(type, "ascii");
  const lenBuf = Buffer.alloc(4);
  lenBuf.writeUInt32BE(data.length, 0);
  const crcInput = Buffer.concat([typeBuf, data]);
  const crcBuf = Buffer.alloc(4);
  crcBuf.writeUInt32BE(crc32(crcInput), 0);
  return Buffer.concat([lenBuf, typeBuf, data, crcBuf]);
}

function encodeRgbaPng(width, height, pixels) {
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // RGBA
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;

  const stride = width * 4 + 1;
  const raw = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) {
    raw[y * stride] = 0; // filter type 0
    pixels.copy(raw, y * stride + 1, y * width * 4, (y + 1) * width * 4);
  }
  const idat = deflateSync(raw);
  return Buffer.concat([signature, pngChunk("IHDR", ihdr), pngChunk("IDAT", idat), pngChunk("IEND", Buffer.alloc(0))]);
}

function fillRect(pixels, x1, y1, x2, y2, rgba) {
  const sx = Math.max(0, x1);
  const ex = Math.min(WIDTH - 1, x2);
  const sy = Math.max(0, y1);
  const ey = Math.min(HEIGHT - 1, y2);
  for (let y = sy; y <= ey; y++) {
    for (let x = sx; x <= ex; x++) {
      const idx = (y * WIDTH + x) * 4;
      pixels[idx] = rgba[0];
      pixels[idx + 1] = rgba[1];
      pixels[idx + 2] = rgba[2];
      pixels[idx + 3] = rgba[3];
    }
  }
}

const htmlPath = resolve("public/index.html");
const htmlRaw = readFileSync(htmlPath);
const htmlText = htmlRaw.toString("utf-8");
const htmlDigest = createHash("sha256").update(htmlRaw).digest("hex");

const pixels = Buffer.alloc(WIDTH * HEIGHT * 4);
// 背景色: (245, 247, 250, 255)
fillRect(pixels, 0, 0, WIDTH - 1, HEIGHT - 1, [245, 247, 250, 255]);

const hasTitleInput = /id=["']task-title["']/.test(htmlText);
const hasSubmitBtn = /id=["']submit-btn["']/.test(htmlText);
const hasPriorityInput = /id=["']task-priority["']/.test(htmlText);

// ヘッダーバー（HTML変化時は色相・幅シグネチャを変更して視覚差分を出力）
const headerColor =
  htmlDigest === BASELINE_HTML_SHA256 ? [30, 64, 175, 255] : [180, 83, 9, 255];
fillRect(pixels, 16, 16, 304, 48, headerColor);

// 入力欄枠線・背景
if (hasTitleInput) {
  fillRect(pixels, 16, 64, 220, 96, [148, 163, 184, 255]);
  fillRect(pixels, 17, 65, 219, 95, [255, 255, 255, 255]);
}

// 登録ボタン
if (hasSubmitBtn) {
  const btnColor = htmlDigest === BASELINE_HTML_SHA256 ? [22, 163, 74, 255] : [15, 118, 110, 255];
  fillRect(pixels, 232, 64, 304, 96, btnColor);
}

// ベースライン以外のHTML更新（追加要素や属性変更など）は下部プレビュー帯にも反映
if (htmlDigest !== BASELINE_HTML_SHA256) {
  const tagCount = (htmlText.match(/<[a-zA-Z][^>]*>/g) || []).length;
  const barWidth = Math.min(288, 40 + tagCount * 12 + (hasPriorityInput ? 16 : 0));
  fillRect(pixels, 16, 116, 16 + barWidth, 140, [51, 65, 85, 255]);
}

const outPath = resolve("artifacts/screenshots/candidates/scr-001-list.png");
mkdirSync(resolve("artifacts/screenshots/candidates"), { recursive: true });
writeFileSync(outPath, encodeRgbaPng(WIDTH, HEIGHT, pixels));
console.log(`Captured candidate screenshot: ${outPath} (html_sha256=${htmlDigest.slice(0, 12)})`);
