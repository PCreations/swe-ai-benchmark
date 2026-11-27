// Checks that nothing the bench writes for the agents names a scenario period: no `P<n>` outside a clause
// identifier (`P7.R2`). Renders, for every step of the pilot path, the request, docs/api.yaml, docs/ui.md,
// docs/service.md, the tracker files and the session instructions, and lists what remains.
//   node dry-run/check-period-leak.mjs [manifest]      (default: manifests/pilot.json)
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'
const HERE = path.dirname(fileURLToPath(import.meta.url))
const dist = (f) => import(path.join(HERE, '..', 'dist', f))
const { loadManifest, planSteps } = await dist('plan.js')
const R = await dist('request.js')
const { loadUiOracle } = await dist('ui.js')
const m = loadManifest(process.argv[2] ?? path.join(HERE, '..', 'manifests', 'pilot.json'))
const ui = await loadUiOracle(m)
const LEAK = /\bP\d+\b(?!\.R\d)/g
const hits = new Map() // source kind -> Map(match context -> count)
const scan = (kind, where, text) => {
  for (const x of text.matchAll(LEAK)) {
    const ctx = text.slice(Math.max(0, x.index - 45), x.index + x[0].length + 25).replace(/\s+/g, ' ')
    const k = hits.get(kind) ?? new Map()
    k.set(ctx, (k.get(ctx) ?? new Set()).add(where))
    hits.set(kind, k)
  }
}
const E = await dist('english.js')
/** Splits a request into the engine's wording and the scenario content it quotes (rule text, clarifications,
 *  headlines, examples), by removing exactly the strings the overlay returned. Rules cite periods themselves. */
const splitRequest = (step, text) => {
  let wording = text.replace(/```json[\s\S]*?```/g, '')
  const rules = []
  const clauses = [...step.added, ...step.restored, ...step.leaving.map((l) => l.clause)]
  for (const c of clauses) {
    for (const piece of [E.clauseTextEn(c), E.clauseClarificationsEn(c, step.target.period), E.clauseHeadlineEn(c)]) {
      if (piece === '') continue
      rules.push(piece)
      wording = wording.split(piece).join('')
    }
  }
  return { wording, rules: rules.join('\n') }
}
for (const step of planSteps(m.path)) {
  const req = splitRequest(step, R.renderRequest(step, ui))
  scan('request: engine wording', step.key, req.wording)
  scan('request: rule text, clarifications, headlines (scenario content)', step.key, req.rules)
  const docs = R.stepDocs(step, ui)
  scan('docs/api.yaml', step.key, docs[R.API_PATH])
  scan('docs/ui.md', step.key, docs[R.UI_PATH])
  scan('docs/service.md', step.key, docs[R.SERVICE_PATH])
  const ticket = { rank: 1, count: 2, ticket: { title: 't', description: 'd', criteria: ['c'], origin: 'request' } }
  for (const arm of [...m.arms, ...m.disabled_arms]) {
    scan('session instructions', step.key, [R.splitPrompt(step.key, 8, arm.instruction), R.deliveryPrompt(step.key, ticket, arm.instruction), R.deliveryPrompt(step.key, null, arm.instruction), R.fixPrompt(step.key, arm.instruction, false), R.fixPrompt(step.key, arm.instruction, true), R.qaPrompt({ url: 'http://127.0.0.1:1', explored: step.key })].join('\n'))
  }
}
scan('tracker (engine files)', '-', Object.values(R.trackerFiles({ tickets: [], backlogs: [], incidents: [], qa: [] })).join('\n'))
let engine = 0
for (const [kind, k] of hits) {
  const scenario = kind.includes('scenario content') || kind === 'docs/api.yaml'
  console.log(`\n== ${kind}: ${k.size} distinct occurrence(s)${scenario ? '' : '  <-- written by the bench'}`)
  if (!scenario) engine += k.size
  for (const [ctx, where] of [...k].slice(0, scenario ? 6 : 50)) console.log(`   [${[...where].slice(0, 3).join(',')}${where.size > 3 ? ',…' : ''}] …${ctx}…`)
  if (scenario && k.size > 6) console.log(`   … and ${k.size - 6} more`)
}
console.log(`\nUI oracle: ${ui.impl}\nperiod numbers in text written by the bench or the UI oracle: ${engine}`)
process.exitCode = engine === 0 ? 0 : 1
