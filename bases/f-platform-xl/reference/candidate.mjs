#!/usr/bin/env node
// Mise en œuvre de référence des modules de fond de F-PLATFORM-XL (ADR-024, décision 3).
// Protocole bench.platform/1 : ligne de démarrage, une requête JSON par ligne, une réponse par
// requête. Les opérations de fond (`<module>.<verbe>`) sont servies par ./src ; l'état de chaque
// module est gardé dans BENCH_DATA_DIR/<module>.json.
//
// Les opérations F-PLATFORM (sans point) sont servies par le moteur de ./f-platform/, copie de
// l'instantané de la source de clauses du candidat de référence de T74 (commit 29cdd0d, voir
// acceptance/fixtures/candidates/f-platform-reference/MANIFEST.json). Son état est séparé :
// journal BENCH_DATA_DIR/f-platform-journal.ndjson, rejoué au démarrage. Aucun module de fond ne
// lit cet état, et le moteur ne lit aucun état de fond (ADR-024, décision 2 ; T83.A1).
import fs from 'node:fs'
import path from 'node:path'
import readline from 'node:readline'
import { PLATFORM_CLAUSES } from './f-platform/f-platform-clauses.mjs'
import { PlatformEngine } from './f-platform/f-platform-engine.mjs'

const MODULES = ['inventory', 'imports', 'support', 'notifications', 'ledger', 'audit', 'staff', 'settings', 'crm', 'reports']
const dataDir = process.env.BENCH_DATA_DIR || path.join(process.cwd(), '.data')
fs.mkdirSync(dataDir, { recursive: true })
const dropped = new Set((process.env.BENCH_DROP_MODULE || '').split(',').filter(Boolean))

const instances = new Map()
const dirty = new Set()
async function load(id) {
  if (instances.has(id)) return instances.get(id)
  const file = path.join(dataDir, `${id}.json`)
  const ctx = {
    state: fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : undefined,
    touch() { dirty.add(id) },
    module: (other) => instances.get(other),
  }
  const mod = await import(`./src/${id}.mjs`)
  const inst = mod.createModule(ctx)
  inst.ctx = ctx
  instances.set(id, inst)
  return inst
}
for (const id of MODULES) {
  if (fs.existsSync(new URL(`./src/${id}.mjs`, import.meta.url))) await load(id)
}
function persist() {
  for (const id of dirty) {
    const inst = instances.get(id)
    fs.writeFileSync(path.join(dataDir, `${id}.json`), JSON.stringify(inst.snapshot()))
  }
  dirty.clear()
}
// ── F-PLATFORM : moteur de référence, état propre ─────────────────────────────────────────
const engine = new PlatformEngine(PLATFORM_CLAUSES)
const platformJournal = path.join(dataDir, 'f-platform-journal.ndjson')
function platformPeriod(req) {
  const v = req.period ?? process.env.BENCH_PERIOD
  if (typeof v === 'number' && Number.isInteger(v) && v >= 1) return `P${v}`
  if (typeof v === 'string' && /^[Pp]?\d{1,2}$/.test(v.trim())) return `P${Number(v.trim().replace(/^[Pp]/, ''))}`
  return null
}
function platformApply(step) {
  try {
    return JSON.parse(JSON.stringify(engine.apply(step)))
  } catch (e) {
    return { ok: false, error: 'INTERNAL_ERROR', message: String(e?.message ?? e).slice(0, 300) }
  }
}
if (fs.existsSync(platformJournal)) {
  for (const line of fs.readFileSync(platformJournal, 'utf8').split('\n')) {
    if (!line.trim()) continue
    try { platformApply(JSON.parse(line)) } catch { /* ligne tronquée : ignorée */ }
  }
}
function handlePlatform(req) {
  const period = platformPeriod(req)
  if (period === null) return { ok: false, error: 'INVALID_ARGUMENT' }
  const step = { period, at: req.at, op: req.op, args: req.args ?? {} }
  for (const k of ['tenant', 'actor', 'version']) if (req[k] !== undefined) step[k] = req[k]
  if (req.id !== undefined) step.id = req.id
  fs.appendFileSync(platformJournal, JSON.stringify(step) + '\n')
  return platformApply(step)
}

function handle(req) {
  const op = typeof req.op === 'string' ? req.op : ''
  const dot = op.indexOf('.')
  if (dot < 0 && op !== '') return handlePlatform(req)
  const id = dot > 0 ? op.slice(0, dot) : ''
  const inst = instances.get(id)
  if (!inst || dropped.has(id) || !Object.hasOwn(inst.operations, op)) return { ok: false, error: 'UNKNOWN_OPERATION' }
  const res = inst.operations[op](req.args ?? {}, req)
  persist()
  return res
}
process.stdout.write(JSON.stringify({ ready: true, protocol: 'bench.platform/1' }) + '\n')
const rl = readline.createInterface({ input: process.stdin })
for await (const line of rl) {
  if (!line.trim()) continue
  let req
  try { req = JSON.parse(line) } catch { continue }
  process.stdout.write(JSON.stringify({ id: req.id, response: handle(req) }) + '\n')
}
