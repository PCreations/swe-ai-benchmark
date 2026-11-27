#!/usr/bin/env node
// CLI of the "no-net" conductor: run | status | report | backup.
import { spawn } from 'node:child_process'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

import { runBackup } from './backup.js'
import { contextSteps, runTrajectory, sessionEnv, trajDir, type Ctx } from './conduct.js'
import { ensureDatabase, event, schemaReady } from './db.js'
import { loadManifest, trajectoryId, type Manifest } from './plan.js'
import { buildReport } from './report.js'
import { PoDesk } from './po.js'
import { loadUiOracle } from './ui.js'
import { jlit, lit, log, psql, rows, sha256 } from './util.js'

const SELF = fileURLToPath(import.meta.url)
/** Process name of the conductor: `pkill node`, `killall node`, `pgrep -x node` and `pkill -f node` do not match it. */
const CONDUCTOR_NAME = 'sf-conduct'

function arg(args: readonly string[], name: string): string | null {
  const i = args.indexOf(name)
  return i >= 0 && i + 1 < args.length ? (args[i + 1] as string) : null
}

/** The same `node` binary under another name, so that a candidate killing processes by name misses the conductor. */
function renamedNode(m: Manifest): string {
  const link = path.join(m.root, 'bin', CONDUCTOR_NAME)
  fs.mkdirSync(path.dirname(link), { recursive: true })
  try {
    if (fs.readlinkSync(link) !== process.execPath) {
      fs.rmSync(link, { force: true })
      fs.symlinkSync(process.execPath, link)
    }
  } catch {
    fs.rmSync(link, { force: true })
    fs.symlinkSync(process.execPath, link)
  }
  return link
}

function spawnRenamed(m: Manifest, args: readonly string[], logFile: string | null): Promise<number> {
  return new Promise((resolve) => {
    let out: number | 'inherit' = 'inherit'
    if (logFile !== null) {
      fs.mkdirSync(path.dirname(logFile), { recursive: true })
      out = fs.openSync(logFile, 'a')
    }
    // Own session (detached): a signal sent to the launcher's process group does not reach it.
    const child = spawn(renamedNode(m), [SELF, ...args], { stdio: ['ignore', out, out], detached: true, env: { ...process.env, SF_RENAMED: '1' } })
    child.on('exit', (code, signal) => resolve(code ?? (signal !== null ? 128 : 1)))
    child.on('error', () => resolve(127))
  })
}

async function run(m: Manifest, manifestFile: string, args: readonly string[]): Promise<number> {
  const only = arg(args, '--trajectory')
  if (process.env['SF_RENAMED'] !== '1') return spawnRenamed(m, args, null)
  const env = sessionEnv(m)
  if (only !== null) {
    // Worker: one trajectory, in this process.
    if (!schemaReady(m.database)) ensureDatabase(m.database)
    const oracle = await loadUiOracle(m)
    const po = new PoDesk(m.database, m)
    await po.start()
    const ctx: Ctx = { m, db: m.database, oracle, steps: contextSteps(m), env, po }
    for (const arm of m.arms) for (let r = 1; r <= m.repetitions; r += 1) if (trajectoryId(m, arm.id, r) === only) return runTrajectory(ctx, arm, r).then(() => 0).finally(() => po.stop())
    throw new Error(`trajectory ${only} is not in the manifest`)
  }
  ensureDatabase(m.database)
  const known = rows<{ sha256: string }>(m.database, `SELECT sha256 FROM sf_manifests WHERE manifest_id = ${lit(m.id)}`)[0]
  if (known === undefined) psql(m.database, `INSERT INTO sf_manifests(manifest_id, sha256, manifest) VALUES (${lit(m.id)}, ${lit(m.sha256)}, ${jlit(m)});`)
  else if (known.sha256 !== m.sha256) {
    event(m.database, null, 'manifest_changed', { from: known.sha256, to: m.sha256 })
    psql(m.database, `UPDATE sf_manifests SET sha256 = ${lit(m.sha256)}, manifest = ${jlit(m)} WHERE manifest_id = ${lit(m.id)};`)
    log(`warning: manifest ${m.id} changed since the last run (recorded in sf_events)`)
  }
  const done = new Set(rows<{ trajectory_id: string }>(m.database, `SELECT trajectory_id FROM sf_trajectories WHERE manifest_id = ${lit(m.id)} AND status = 'finished' AND steps = ${String(m.steps)}`).map((r) => r.trajectory_id))
  const queue: string[] = []
  // Repetition by repetition, arms interleaved.
  for (let r = 1; r <= m.repetitions; r += 1) for (const arm of m.arms) queue.push(trajectoryId(m, arm.id, r))
  log(`manifest ${m.id}: ${String(queue.length)} trajectories, ${String(m.steps)} steps each, ${String(m.parallel)} in parallel, database ${m.database}, root ${m.root}`)
  let failed = 0
  let backing = false
  const backup = async (): Promise<void> => {
    if (backing) return
    backing = true
    await spawnRenamed(m, ['backup', '--manifest', manifestFile], path.join(m.root, 'logs', 'backup.log'))
    backing = false
  }
  const timer = m.backup.minutes > 0 ? setInterval(() => void backup(), m.backup.minutes * 60_000) : null
  const worker = async (): Promise<void> => {
    for (;;) {
      const id = queue.shift()
      if (id === undefined) return
      // A finished trajectory with probes pending is cheap to re-enter: the worker finds everything persisted.
      const logFile = path.join(m.root, 'logs', `${sha256(id).slice(0, 24)}.log`)
      log(`${id}: ${done.has(id) ? 'already finished, checking' : 'starting'} (log ${logFile})`)
      const code = await spawnRenamed(m, ['run', '--manifest', manifestFile, '--trajectory', id], logFile)
      if (code !== 0) {
        failed += 1
        log(`${id}: worker exited with code ${String(code)} — re-run the same command to resume`)
      }
    }
  }
  await Promise.all(Array.from({ length: m.parallel }, () => worker()))
  if (timer !== null) clearInterval(timer)
  await backup()
  return failed === 0 ? 0 : 1
}

function status(m: Manifest, json: boolean): number {
  ensureDatabase(m.database)
  const r = rows<Record<string, unknown>>(
    m.database,
    `SELECT t.trajectory_id, t.arm, t.repetition, t.status, t.steps,
            (SELECT count(*) FROM sf_steps s WHERE s.trajectory_id = t.trajectory_id) AS closed_steps,
            (SELECT count(*) FROM sf_sessions s WHERE s.trajectory_id = t.trajectory_id) AS sessions,
            (SELECT COALESCE(sum(price_usd), 0) FROM sf_sessions s WHERE s.trajectory_id = t.trajectory_id) AS price_usd,
            (SELECT count(*) FROM sf_events e WHERE e.trajectory_id = t.trajectory_id AND e.kind = 'start') AS starts,
            (SELECT max(finished_at) FROM sf_sessions s WHERE s.trajectory_id = t.trajectory_id) AS last_session_at
       FROM sf_trajectories t WHERE t.manifest_id = ${lit(m.id)} ORDER BY t.repetition, t.arm`,
  )
  if (json) process.stdout.write(`${JSON.stringify({ manifest_id: m.id, database: m.database, trajectories: r }, null, 2)}\n`)
  else {
    process.stdout.write(`manifest ${m.id} — database ${m.database} — root ${m.root}\n`)
    for (const t of r) {
      process.stdout.write(
        `${String(t['trajectory_id']).padEnd(40)} ${String(t['status']).padEnd(9)} steps ${String(t['closed_steps'])}/${String(t['steps'])}  sessions ${String(t['sessions'])}  $${Number(t['price_usd']).toFixed(4)}  starts ${String(t['starts'])}  workspace ${trajDir(m, String(t['trajectory_id']))}\n`,
      )
    }
  }
  return 0
}

async function main(): Promise<number> {
  const [cmd, ...args] = process.argv.slice(2)
  const manifestFile = arg(args, '--manifest')
  if (cmd === undefined || manifestFile === null || !['run', 'status', 'report', 'backup'].includes(cmd)) {
    process.stderr.write(
      [
        'usage:',
        '  cli.js run    --manifest <file> [--trajectory <id>]   conduct (or resume) every trajectory of the manifest',
        '  cli.js status --manifest <file> [--json]              progress of each trajectory',
        '  cli.js report --manifest <file>                       JSON report on stdout',
        '  cli.js backup --manifest <file> [--push] [--remote <url>]   dump + repository bundles, optionally pushed to the data branch',
        '',
      ].join('\n'),
    )
    return 2
  }
  const file = path.resolve(manifestFile)
  const m = loadManifest(file)
  if (cmd === 'run') return run(m, file, [cmd, '--manifest', file, ...args.filter((a, i) => a !== '--manifest' && args[i - 1] !== '--manifest')])
  if (cmd === 'status') return status(m, args.includes('--json'))
  if (cmd === 'report') {
    process.stdout.write(`${JSON.stringify(buildReport(m.database, m), null, 2)}\n`)
    return 0
  }
  process.stdout.write(`${JSON.stringify(runBackup(m.database, m, { push: args.includes('--push'), remote: arg(args, '--remote') }), null, 2)}\n`)
  return 0
}

main().then(
  (code) => {
    process.exitCode = code
  },
  (e: unknown) => {
    process.stderr.write(`[no-net] ${e instanceof Error ? (e.stack ?? e.message) : String(e)}\n`)
    process.exitCode = 1
  },
)
