// The hidden, asynchronous measure. The browser is never a blocking gate: when a step closes, its delivered commit
// is archived and a measure is scheduled. It runs in parallel with what follows, on a separate deployment of that
// commit (its own directory, database, topics and port), and replays through the interface the targeted sequences of
// the clauses in force (all of them, or a seed-drawn sample). The HTTP side of the measure is the full NET gate the
// last acceptance control already played on that same commit; only a step without acceptance (a pure screen
// redesign) has the gate played here. When a measure completes, its results (`sf_measures`) and the incident draws
// (`sf_incidents`) are written in one transaction with its `done` mark: a measure is never counted twice, and one
// interrupted by a hard stop is simply played again.
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as path from 'node:path'

import { provisionTrajectoryService, type PlatformNetQaReportEntry } from './bricks.js'
import { ruleTextEn } from './english.js'
import { controlSeed, httpSymptom, runControl, sampleClauses, type ControlRow } from './gate.js'
import type { Manifest, StepPlan } from './plan.js'
import type { UiOracle } from './ui.js'
import { bool, isObj, jlit, lit, log, psql, rmrf, rows, sha256, uniform, type Json } from './util.js'

export interface MeasureContext {
  readonly m: Manifest
  readonly db: string
  readonly oracle: UiOracle
  readonly steps: readonly StepPlan[]
  readonly env: Record<string, string | undefined>
  readonly trajectoryId: string
  readonly arm: string
  readonly pairing: string
  /** Directory of the trajectory (deployments go under `<dir>/measure/`). */
  readonly dir: string
}

export const measureArchive = (m: Manifest, trajectoryId: string, step: number, label: string): string =>
  path.join(m.root, 'archives', sha256(trajectoryId).slice(0, 24), `measure-S${String(step)}-${label}.tar`)

/** Archives the commit to measure (so the workspace, or a probe copy, can move on or be discarded) and returns the
 *  SQL that schedules the measure — to be run in the transaction that closes the step. */
export function scheduleMeasureSql(m: Manifest, trajectoryId: string, repoDir: string, commit: string, step: number, label: string, target: StepPlan): string {
  const file = measureArchive(m, trajectoryId, step, label)
  fs.mkdirSync(path.dirname(file), { recursive: true })
  execFileSync('git', ['archive', '--format=tar', '-o', file, commit], { cwd: repoDir, stdio: ['ignore', 'ignore', 'pipe'] })
  return `INSERT INTO sf_measure_runs(trajectory_id, step, label, commit_sha, archive_path, period, revision)
          VALUES (${lit(trajectoryId)}, ${String(step)}, ${lit(label)}, ${lit(commit)}, ${lit(file)}, ${String(target.target.period)}, ${String(target.target.revision)}) ON CONFLICT DO NOTHING;`
}

/** Clauses replayed through the interface: all in force, or the step's own plus N older ones drawn by seed
 *  (the seed is the control seed of the step: identical across the arms of one repetition). */
export function uiClausesOf(m: Manifest, plan: StepPlan, pairing: string): string[] {
  const all = plan.active.map((c) => c.id)
  const n = m.measure.ui_old_clauses
  if (n === null) return all
  const own = [...plan.added, ...plan.restored].map((c) => c.id)
  return [...new Set([...own, ...sampleClauses(all.filter((c) => !own.includes(c)), n, `sf-measure-sample|${controlSeed(pairing, plan.index)}`)])].sort()
}

interface RunRow {
  step: number
  label: string
  commit_sha: string
  archive_path: string
  status: string
}

export class Measurer {
  private running = 0
  private readonly waiting: (() => void)[] = []
  private readonly jobs: Promise<void>[] = []
  private readonly freeSlots: number[]
  private readonly started = new Set<string>()

  constructor(private readonly c: MeasureContext) {
    this.freeSlots = Array.from({ length: c.m.measure.concurrency }, (_, i) => i)
  }

  /** Starts (in the background, within the concurrency bound) every scheduled measure that is not done. */
  kick(): void {
    const pending = rows<RunRow>(this.c.db, `SELECT step, label, commit_sha, archive_path, status FROM sf_measure_runs WHERE trajectory_id = ${lit(this.c.trajectoryId)} AND status <> 'done' ORDER BY step, label`)
    for (const r of pending) {
      const key = `${String(r.step)}|${r.label}`
      if (this.started.has(key)) continue
      this.started.add(key)
      this.jobs.push(
        this.withSlot((slot) => this.play(r, slot)).catch((e: unknown) => {
          // A measure never blocks or fails the trajectory: it stays pending and is played again at the next start.
          this.started.delete(key)
          log(`${this.c.trajectoryId} step ${String(r.step)}: measure ${r.label} failed, left pending — ${e instanceof Error ? e.message : String(e)}`)
        }),
      )
    }
  }

  /** Resolves when every measure started so far has ended. */
  async idle(): Promise<void> {
    for (let n = -1; n !== this.jobs.length; ) {
      n = this.jobs.length
      await Promise.all(this.jobs)
    }
  }

  private async withSlot(run: (slot: number) => Promise<void>): Promise<void> {
    if (this.running >= this.c.m.measure.concurrency) await new Promise<void>((ok) => this.waiting.push(ok))
    this.running += 1
    const slot = this.freeSlots.shift() ?? 0
    try {
      await run(slot)
    } finally {
      this.freeSlots.push(slot)
      this.running -= 1
      this.waiting.shift()?.()
    }
  }

  private async play(r: RunRow, slot: number): Promise<void> {
    const { c } = this
    const t0 = Date.now()
    const where = `trajectory_id = ${lit(c.trajectoryId)} AND step = ${String(r.step)} AND label = ${lit(r.label)}`
    psql(c.db, `UPDATE sf_measure_runs SET attempts = attempts + 1, started_at = now() WHERE ${where};`)
    // What is judged: the step's own target, or for the "next step" probe the target of the step after.
    const plan = (r.label === 'probe-next' ? c.steps[r.step] : c.steps[r.step - 1]) as StepPlan
    const deployDir = path.join(c.dir, 'measure', `S${String(r.step)}-${r.label}`)
    rmrf(deployDir)
    fs.mkdirSync(deployDir, { recursive: true })
    execFileSync('tar', ['-x', '-f', r.archive_path, '-C', deployDir], { stdio: ['ignore', 'ignore', 'pipe'] })
    const service = await provisionTrajectoryService({ trajectoryId: `${c.trajectoryId}|measure|${String(slot)}` })
    // HTTP side: the full gate of the last control played on this very commit, when there is one.
    const gateScope = r.label === 'trajectory' ? 'acceptance' : r.label
    const last = rows<{ http: Json; commit_sha: string }>(
      c.db,
      `SELECT http, commit_sha FROM sf_controls WHERE trajectory_id = ${lit(c.trajectoryId)} AND step = ${String(r.step)} AND scope = ${lit(gateScope)} ORDER BY turn DESC LIMIT 1`,
    )[0]
    const reuse = last !== undefined && last.commit_sha === r.commit_sha && last.http['skipped'] !== true
    const uiClauses = uiClausesOf(c.m, plan, c.pairing)
    const control: ControlRow = await runControl(
      c.db,
      {
        trajectoryId: c.trajectoryId,
        arm: c.arm,
        step: plan,
        persistStep: r.step,
        scope: r.label === 'trajectory' ? 'measure' : `measure:${r.label}`,
        turn: 0,
        workspaceDir: deployDir,
        commit: r.commit_sha,
        service,
        seed: controlSeed(c.pairing, plan.index),
        env: c.env,
        httpTargets: new Set(),
        differential: true,
        uiTargets: new Set(uiClauses),
        removedRoutes: [],
        ...(reuse ? { skipHttp: { serviceFailure: last.http['service_failure'] === true } } : {}),
      },
      c.oracle,
    )
    const http = reuse ? last.http : null
    const down = reuse ? http?.['service_failure'] === true : control.service_failure
    const httpRed = new Set<string>(reuse ? (Array.isArray(http?.['red']) ? (http['red'] as string[]) : []) : (control.http_red_all ?? []))
    const entries = (reuse ? (Array.isArray(http?.['entries']) ? http['entries'] : []) : control.http_entries) as readonly PlatformNetQaReportEntry[]
    const built = !(reuse ? http?.['skipped'] === true : control.http_red_all === null && !control.service_failure)
    const sql: string[] = ['BEGIN;']
    if (r.label === 'trajectory') {
      const p = c.m.incidents.probability
      let rank = 0
      for (const cl of plan.active) {
        const entry = entries.find((e) => e.id === cl.id)
        const httpOk = built && !down && !httpRed.has(cl.id)
        const replayed = uiClauses.includes(cl.id)
        const v = control.ui.find((x) => x.clause === cl.id)
        const uiOk = !down && v !== undefined && v.passed
        const httpFinding = httpOk ? null : entry !== undefined ? httpSymptom(entry) : 'The service does not start.'
        const uiFinding = down ? 'The application does not respond: the home page does not load.' : (v?.symptom ?? (v === undefined ? 'No interface verdict for this rule.' : null))
        sql.push(`INSERT INTO sf_measures(trajectory_id, step, clause, channel, passed, detail) VALUES (${lit(c.trajectoryId)}, ${String(r.step)}, ${lit(cl.id)}, 'http', ${bool(httpOk)}, ${jlit(httpOk ? null : { finding: httpFinding })}) ON CONFLICT DO NOTHING;`)
        // A clause outside the interface sample is not measured through the interface: no row, not a pass.
        if (replayed || down) sql.push(`INSERT INTO sf_measures(trajectory_id, step, clause, channel, passed, detail) VALUES (${lit(c.trajectoryId)}, ${String(r.step)}, ${lit(cl.id)}, 'ui', ${bool(uiOk)}, ${jlit(uiOk ? null : { finding: uiFinding, kind: v?.kind ?? null, impl: control.ui_impl })}) ON CONFLICT DO NOTHING;`)
        const uiFailed = (replayed || down) && !uiOk
        if (httpOk && !uiFailed) continue
        // One draw per failing clause and per measured step; the seed is shared by the arms of one repetition, so two
        // arms failing the same clause at the same step get the same draw. Only the arrival time may differ.
        const seed = `sf-incident|${c.pairing}|${cl.id}|S${String(r.step)}`
        const u = uniform(seed)
        const drawn = u < p
        if (drawn) rank += 1
        const channel = uiFailed && !down ? 'ui' : 'http'
        const symptom = (channel === 'ui' ? uiFinding : httpFinding) ?? 'The rule is not respected.'
        sql.push(
          `INSERT INTO sf_incidents(trajectory_id, step, clause, seed, draw, probability, drawn, channel, rule_text, symptom, incident_id)
           VALUES (${lit(c.trajectoryId)}, ${String(r.step)}, ${lit(cl.id)}, ${lit(seed)}, ${String(u)}, ${String(p)}, ${bool(drawn)}, ${lit(channel)}, ${lit(ruleTextEn(cl, plan.target.period))}, ${lit(symptom)},
             ${lit(drawn ? `I-${plan.key}-${String(rank)}` : `not-drawn-${plan.key}-${cl.id}`)}) ON CONFLICT DO NOTHING;`,
        )
      }
    }
    sql.push(
      `UPDATE sf_measure_runs SET status = 'done', finished_at = now(), duration_ms = ${String(Date.now() - t0)}, http_source = ${lit(reuse ? `${gateScope} control` : 'played with the measure')}, ui_clauses = ${String(uiClauses.length)} WHERE ${where};`,
      'COMMIT;',
    )
    psql(c.db, sql.join('\n'))
    rmrf(deployDir)
    log(`${c.trajectoryId} step ${String(r.step)}: measure ${r.label} done (${String(Math.round((Date.now() - t0) / 1000))} s, ${String(uiClauses.length)} clause(s) through the interface, HTTP from ${reuse ? 'the last gate' : 'this measure'})`)
  }
}

export { isObj }
