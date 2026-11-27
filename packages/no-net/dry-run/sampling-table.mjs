// Prints, for every step of a manifest's path, what the hidden interface measurement replays with the manifest's
// `measure.ui` settings, next to the full replay.   node dry-run/sampling-table.mjs [manifest]
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'
const HERE = path.dirname(fileURLToPath(import.meta.url))
const dist = (f) => import(path.join(HERE, '..', 'dist', f))
const { loadManifest, planSteps, pairingKey } = await dist('plan.js')
const { selectUiSequences } = await dist('measure.js')
const m = loadManifest(process.argv[2] ?? path.join(HERE, '..', 'manifests', 'pilot.json'))
const full = { ...m, measure: { ...m.measure, ui: { max_steps_total: null, max_steps_per_sequence: null, max_steps_per_changed_sequence: null, old_clauses: null } } }
const seen = new Map() // clause -> last step at which it was replayed
let worst = 0
console.log('| step | type | target | clauses | full: seq / steps | sample: seq / steps | changed replayed | old replayed | old over cap | old not drawn |')
console.log('|---|---|---|---|---|---|---|---|---|---|')
const gaps = []
for (const step of planSteps(m.path).slice(0, m.steps)) {
  const a = selectUiSequences(full, step, pairingKey(m, 1)).summary
  const sel = selectUiSequences(m, step, pairingKey(m, 1))
  const b = sel.summary
  for (const c of step.active) {
    if (sel.clauses.includes(c.id)) {
      if (seen.has(c.id)) gaps.push(step.index - seen.get(c.id))
      seen.set(c.id, step.index)
    }
  }
  worst = Math.max(worst, b.steps)
  console.log(`| ${step.key} | ${step.type} | P${step.target.period} R${step.target.revision} | ${step.active.length} | ${a.sequences} / ${a.steps} | ${b.sequences} / ${b.steps} | ${b.changed_replayed}/${b.changed_clauses} | ${b.old_replayed}/${b.old_clauses} | ${b.old_over_sequence_cap} | ${b.old_not_drawn} |`)
}
gaps.sort((x, y) => x - y)
console.log(`\nlargest sample: ${worst} steps; steps between two replays of the same clause: median ${gaps[Math.floor(gaps.length / 2)]}, 90th percentile ${gaps[Math.floor(gaps.length * 0.9)]}, max ${gaps[gaps.length - 1]}`)
