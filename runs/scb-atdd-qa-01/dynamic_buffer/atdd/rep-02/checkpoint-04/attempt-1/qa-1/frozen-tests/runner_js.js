// Usage: node runner_js.js <out_dir> <module> <buffer> <cache_dir|-> <path>:<limit> [...]
const path = require("path");
const [outDir, moduleName, buffer, cacheDir, ...ops] = process.argv.slice(2);
const mod = require(path.join(path.resolve(outDir), moduleName));
const results = [];
for (const op of ops) {
  const idx = op.lastIndexOf(":");
  const p = op.slice(0, idx);
  const limit = parseInt(op.slice(idx + 1), 10);
  const opts = { buffer: parseInt(buffer, 10) };
  if (cacheDir !== "-") opts.cache_dir = cacheDir;
  const pre = mod.DynamicPreprocessor(opts);
  const rows = [];
  if (limit !== 0) {
    for (const row of pre(p)) {
      if (row === null || typeof row !== "object" || Array.isArray(row)) {
        throw new Error("row is not a plain object");
      }
      rows.push(row);
      if (limit > 0 && rows.length >= limit) break;
    }
  }
  results.push(rows);
}
process.stdout.write(JSON.stringify(results));
