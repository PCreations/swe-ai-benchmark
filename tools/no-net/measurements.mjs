#!/usr/bin/env node
// Runs N reference gates IN PARALLEL (distinct trajectories) and samples the
// machine meanwhile: load, available memory, Kafka RSS, cumulated PostgreSQL
// RSS, PostgreSQL connections.
//
//   node tools/no-net/measurements.mjs --periods P6,P6,P6,P6 --seed 42
//        [--out file.json] [--candidate reference|fixture]
//   (one gate per element of --periods; a single element = solo measurement)
//
// Stdout: a JSON document { gates: [...], machine: {...} }.
// Exit code: 0 if every gate is green, 1 otherwise.
import { spawn, execFileSync } from 'node:child_process'
import { readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { loadavg, cpus } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const arg = (name, fallback) => {
  const i = process.argv.indexOf(`--${name}`)
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : fallback
}
const periods = String(arg('periods', 'P1')).split(',').filter((x) => x !== '')
const seed = String(arg('seed', '42'))
const outFile = arg('out', null)
const candidate = String(arg('candidate', 'reference'))

const memInfo = () => {
  const t = readFileSync('/proc/meminfo', 'utf8')
  const mb = (k) => Math.round(Number(new RegExp(`${k}:\\s+(\\d+) kB`).exec(t)?.[1] ?? 0) / 1024)
  return { available: mb('MemAvailable'), total: mb('MemTotal') }
}
function rssByKind() {
  let kafka = 0
  let postgres = 0
  let node = 0
  let processes = 0
  for (const e of readdirSync('/proc')) {
    if (!/^\d+$/.test(e)) continue
    try {
      const cmd = readFileSync(`/proc/${e}/cmdline`, 'utf8').replace(/\0/g, ' ')
      const rss = Math.round(Number(/VmRSS:\s+(\d+) kB/.exec(readFileSync(`/proc/${e}/status`, 'utf8'))?.[1] ?? 0) / 1024)
      processes += 1
      if (cmd.includes('kafka.Kafka')) kafka += rss
      else if (cmd.startsWith('postgres')) postgres += rss
      else if (/^(node|npm)\b/.test(cmd)) node += rss
    } catch {
      /* process gone */
    }
  }
  return { kafka, postgres, node, processes }
}
const pgConnections = () => {
  try {
    return Number(execFileSync('psql', ['-tAqX', '-d', 'postgres', '-c', 'select count(*) from pg_stat_activity'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim())
  } catch {
    return null
  }
}
const cpuTimes = () => {
  const [, ...v] = readFileSync('/proc/stat', 'utf8').split('\n')[0].trim().split(/\s+/).map(Number)
  const total = v.reduce((a, b) => a + b, 0)
  return { total, idle: v[3] + v[4] }
}

const samples = []
const c0 = cpuTimes()
const mem0 = memInfo()
const sample = () => samples.push({ load: loadavg()[0], mem: memInfo().available, ...rssByKind(), pg: pgConnections() })
sample()
const timer = setInterval(sample, 5000)

const t0 = Date.now()
const gates = await Promise.all(
  periods.map(
    (p, i) =>
      new Promise((ok) => {
        const c = spawn(process.execPath, [join(HERE, 'reference-gate.mjs'), '--period', p, '--seed', seed, '--candidate', candidate, '--tag', `${i + 1}/${periods.length}`], { stdio: ['ignore', 'pipe', 'pipe'] })
        let so = ''
        let se = ''
        c.stdout.on('data', (d) => (so += d))
        c.stderr.on('data', (d) => (se += d))
        c.on('close', (code) => {
          let j
          try {
            j = JSON.parse(so.trim().split('\n').pop())
          } catch {
            j = { verdict: 'error', error: `unreadable output: ${so.slice(-400)} ${se.slice(-800)}` }
          }
          ok({ code, ...j })
        })
      }),
  ),
)
clearInterval(timer)
sample()
const c1 = cpuTimes()
const max = (k) => Math.max(...samples.map((e) => e[k] ?? 0))
const result = {
  parallel: periods.length,
  periods,
  seed,
  candidate,
  cpus: cpus().length,
  wall_ms: Date.now() - t0,
  gates: gates.map((p) => ({ period: p.period, verdict: p.verdict, scenarios: p.scenarios, restarts: p.restarts, requests: p.requests, gate_wall_ms: p.gate_wall_ms, probe_start_ms: p.probe_start_ms, red_clauses: p.red_clauses, error: p.error })),
  machine: {
    cpu_busy_avg_pct: Number((100 * (1 - (c1.idle - c0.idle) / Math.max(1, c1.total - c0.total))).toFixed(1)),
    load_1min_max: Number(max('load').toFixed(2)),
    mem_total_mb: mem0.total,
    mem_available_before_mb: mem0.available,
    mem_available_min_mb: Math.min(...samples.map((e) => e.mem)),
    kafka_rss_max_mb: max('kafka'),
    postgres_rss_max_mb: max('postgres'),
    node_rss_max_mb: max('node'),
    pg_connections_max: max('pg'),
    samples: samples.length,
  },
}
const text = `${JSON.stringify(result, null, 2)}\n`
if (outFile !== null) writeFileSync(outFile, text)
process.stdout.write(text)
process.exit(gates.every((p) => p.verdict === 'green') ? 0 : 1)
