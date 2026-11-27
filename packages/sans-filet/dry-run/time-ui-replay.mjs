// Times a hidden UI measurement outside any trajectory: the reference candidate (dry-run/reference-candidate.mjs) of
// one (period, revision) is deployed in a scratch directory and the REAL UI oracle replays the sequences the
// conductor would replay — all of them, or the sample of the given `measure` settings.
//   node dry-run/time-ui-replay.mjs <period> <revision> [--step <n> --manifest <file>] [--out <file.json>]
// Without --manifest: every targeted sequence of every clause in force (full replay). Needs PostgreSQL and Kafka.
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'
const HERE = path.dirname(fileURLToPath(import.meta.url))
const dist = (f) => import(path.join(HERE, '..', 'dist', f))
const arg = (n) => { const i = process.argv.indexOf(n); return i >= 0 ? process.argv[i + 1] : null }
const period = Number(process.argv[2])
const revision = Number(process.argv[3] ?? 0)
const { playUi, controlSeed } = await dist('gate.js')
const { provisionTrajectoryService, releaseTrajectoryService, generatePlatformTargetedSequences } = await dist('bricks.js')
const { loadUiOracle } = await dist('ui.js')
const { loadManifest, planSteps, activeClauses } = await dist('plan.js')
const { referenceCandidateFiles } = await import(path.join(HERE, 'reference-candidate.mjs'))
const manifestFile = arg('--manifest')
const m = loadManifest(manifestFile ?? path.join(HERE, '..', 'manifests', 'pilot.json'))
const oracle = await loadUiOracle({ ...m, ui: { ...m.ui, oracle: 'auto' } })
if (oracle.impl === 'stub') throw new Error('UI oracle not built: run packages/ui-oracle/build.sh')
const dir = fs.mkdtempSync(path.join(os.homedir(), '.no-net-timing-'))
for (const [rel, text] of Object.entries(referenceCandidateFiles({ period, revision, journal: path.join(dir, 'journal.jsonl') }))) fs.writeFileSync(path.join(dir, rel), text)
const service = await provisionTrajectoryService({ trajectoryId: `no-net-timing|P${period}|${process.pid}` })
const seed = controlSeed('timing|rep1', period)
let sequences = generatePlatformTargetedSequences({ period, seed }).sequences
let label = 'full replay'
if (manifestFile !== null && arg('--step') !== null) {
  const { selectUiSequences } = await dist('measure.js')
  const step = planSteps(m.path)[Number(arg('--step')) - 1]
  const sel = selectUiSequences(m, step, 'timing|rep1')
  sequences = sel.sequences
  label = `sample of step ${step.key}: ${JSON.stringify(sel.summary)}`
}
const steps = sequences.reduce((a, s) => a + s.steps.length, 0)
const t0 = Date.now()
const out = await playUi({ workspaceDir: dir, service, env: process.env, step: { index: 0, target: { period, revision } }, arm: 'timing' }, oracle, sequences, [])
const ms = Date.now() - t0
await releaseTrajectoryService(service)
fs.rmSync(dir, { recursive: true, force: true })
const v = out.verdicts
const result = { period, revision, label, clauses: activeClauses(period).length, sequences: sequences.length, steps, seconds: Math.round(ms / 1000), ms_per_step: Math.round(ms / Math.max(1, steps)), failed: v.filter((x) => !x.passed).length, incomplete: v.filter((x) => x.incomplete).length, last_step_unverified: v.filter((x) => x.lastStepUnverified).length, errors: out.errors, first_failures: v.filter((x) => !x.passed).slice(0, 3).map((x) => `${x.clause}: ${x.symptom}`) }
console.log(JSON.stringify(result))
if (arg('--out') !== null) fs.writeFileSync(arg('--out'), `${JSON.stringify(result, null, 2)}\n`)
