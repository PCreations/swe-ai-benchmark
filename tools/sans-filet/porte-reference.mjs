#!/usr/bin/env node
// Runs the existing F-PLATFORM-NET QA gate (playPlatformNetControl,
// packages/activities/src/f-platform-net-gate.ts) against a candidate that IS
// the reference model (`bench platform-net serve --period Pn`), on a throwaway
// trajectory. No model call.
//
//   node tools/sans-filet/porte-reference.mjs --period P6 --seed 42
//        [--trajectory <id>] [--keep] [--tag <text>]
//        [--candidate reference|fixture]
//
// --candidate fixture : instead of the reference model, the fake candidate of
// T94 (acceptance/fixtures/platform-net/candidat-net/server.mjs, `postgres`
// variant): same engine, ONE long-lived psql, no Kafka message. It measures the
// gate's own cost against a fast candidate; it is green up to P13 and red
// afterwards (missing events), by construction.
//
// Prerequisite: `eval "$(tools/sans-filet/up.sh)"` and `pnpm build`.
// Stdout: ONE JSON line. Exit code: 0 green, 1 red, 2 error.
import { mkdtempSync, writeFileSync, rmSync, readFileSync, copyFileSync } from 'node:fs'
import { tmpdir, loadavg } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(HERE, '..', '..')
const CLI = join(REPO, 'apps', 'cli', 'dist', 'index.js')

function arg(name, fallback) {
  const i = process.argv.indexOf(`--${name}`)
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : fallback
}
const flag = (name) => process.argv.includes(`--${name}`)

const periodText = String(arg('period', 'P1'))
const period = Number(periodText.replace(/^P/i, ''))
const seed = String(arg('seed', '1'))
const keep = flag('keep')
const tag = arg('tag', null)
const candidate = String(arg('candidate', 'reference'))
const trajectoryId = String(arg('trajectory', `sans-filet-ref-P${period}-${seed}-${process.pid}-${Date.now()}`))

if (candidate !== 'reference' && candidate !== 'fixture') {
  process.stderr.write(`expected --candidate reference|fixture, got ${JSON.stringify(candidate)}\n`)
  process.exit(2)
}
if (!Number.isInteger(period) || period < 1 || period > 24) {
  process.stderr.write(`expected --period Pn (n = 1..24), got ${JSON.stringify(periodText)}\n`)
  process.exit(2)
}
process.env.PGHOST ??= '/var/run/postgresql'
process.env.KAFKA_BROKERS ??= '127.0.0.1:9092'

const memAvailableMb = () => {
  const m = /MemAvailable:\s+(\d+) kB/.exec(readFileSync('/proc/meminfo', 'utf8'))
  return m === null ? null : Math.round(Number(m[1]) / 1024)
}

const A = await import(pathToFileURL(join(REPO, 'packages', 'activities', 'dist', 'index.js')).href)
for (const f of ['provisionTrajectoryService', 'releaseTrajectoryService', 'startCandidateService', 'playPlatformNetControl', 'platformNetControlPlan', 'platformNetControlScores']) {
  if (typeof A[f] !== 'function') {
    process.stderr.write(`@bench/activities (dist) does not export ${f}: run \`pnpm build\`\n`)
    process.exit(2)
  }
}

// The "candidate" workspace: an npm project whose `npm start` launches the
// reference model for the period. The gate starts it exactly like a real
// candidate (npm start, PORT / DATABASE_URL / KAFKA_BROKERS, GET /health).
const workspace = mkdtempSync(join(tmpdir(), 'sans-filet-ref-'))
if (candidate === 'reference') {
  writeFileSync(
    join(workspace, 'package.json'),
    `${JSON.stringify({ name: 'sans-filet-candidate-reference', version: '1.0.0', private: true, scripts: { start: `node ${JSON.stringify(CLI)} platform-net serve --period P${period}` } }, null, 2)}\n`,
  )
} else {
  const F = join(REPO, 'acceptance', 'fixtures')
  copyFileSync(join(F, 'platform-net', 'candidat-net', 'server.mjs'), join(workspace, 'server.mjs'))
  // Keys of t94-service.json are those the fixture reads (French, not ours).
  writeFileSync(
    join(workspace, 't94-service.json'),
    JSON.stringify({
      variante: 'postgres',
      periode: period,
      journal: join(workspace, 'journal', 'service.jsonl'),
      moteur: join(F, 'candidates', 'f-platform-reference', 'f-platform-engine.mjs'),
      clauses: join(F, 'candidates', 'f-platform-reference', 'f-platform-clauses.mjs'),
      correspondance: join(REPO, 'acceptance', 'reference-platform-net', 'correspondance.json'),
      contrats: join(REPO, 'acceptance', 'reference-platform-net', 'contracts'),
    }),
  )
  writeFileSync(join(workspace, 'package.json'), `${JSON.stringify({ name: 'sans-filet-candidate-fixture', version: '1.0.0', private: true, type: 'module', scripts: { start: 'node server.mjs' } })}\n`)
}

const t0 = Date.now()
let service = null
let code = 2
const out = { period: `P${period}`, seed, candidate, trajectory: trajectoryId, ...(tag === null ? {} : { tag }) }
try {
  const plan = A.platformNetControlPlan(period, seed)
  const requests = plan.scenarios.reduce((n, s) => n + s.steps.length, 0)
  const tPlan = Date.now()
  service = await A.provisionTrajectoryService({ trajectoryId })
  const tProv = Date.now()

  // Probe: one idle start + stop of the service (the fixed cost paid at every
  // scenario and at every restart).
  const inst = await A.startCandidateService({ workspaceDir: workspace, service })
  const tReady = Date.now()
  await inst.stop()
  const tStopped = Date.now()

  const mem0 = memAvailableMb()
  const d = await A.playPlatformNetControl({ workspaceDir: workspace, service, periodIndex: period, seed })
  const tEnd = Date.now()
  const scores = A.platformNetControlScores(d)
  const failed = d.scenarios.filter((s) => s.failed).length
  const green = d.red.length === 0 && !d.serviceFailure && failed === 0
  Object.assign(out, {
    verdict: green ? 'green' : 'red',
    green,
    red_clauses: d.red,
    service_failure: d.serviceFailure,
    scenarios: plan.scenarios.length,
    targeted_scenarios: plan.scenarios.filter((s) => s.kind === 'targeted').length,
    differential_scenarios: plan.scenarios.filter((s) => s.kind === 'differential').length,
    failed_scenarios: failed,
    restarts: d.restarts.length,
    service_starts: plan.scenarios.length + d.restarts.length,
    requests,
    differential_score: scores.differential,
    targeted_clauses: Object.keys(scores.targeted).length,
    gate_wall_ms: tEnd - tStopped,
    plan_ms: tPlan - t0,
    provision_ms: tProv - tPlan,
    probe_start_ms: tReady - tProv,
    probe_stop_ms: tStopped - tReady,
    ms_per_scenario: Math.round((tEnd - tStopped) / Math.max(1, plan.scenarios.length)),
    mem_available_mb: { before: mem0, after: memAvailableMb() },
    load_1min: Number(loadavg()[0].toFixed(2)),
  })
  if (!green) out.first_entry = d.entries[0] ?? null
  code = green ? 0 : 1
} catch (e) {
  out.verdict = 'error'
  out.error = e instanceof Error ? (e.stack ?? e.message) : String(e)
  code = 2
} finally {
  if (service !== null && !keep) {
    try {
      await A.releaseTrajectoryService(service)
    } catch (e) {
      out.release_error = e instanceof Error ? e.message : String(e)
    }
  }
  rmSync(workspace, { recursive: true, force: true })
}
out.total_wall_ms = Date.now() - t0
process.stdout.write(`${JSON.stringify(out)}\n`)
process.exit(code)
