#!/usr/bin/env node
// @bench/ui-oracle — prints, as Markdown tables, what the calibration result files say.
import * as fs from 'node:fs'
import * as path from 'node:path'

type Json = Record<string, unknown>
const dir = process.argv[2] ?? 'calibration/results'
const files = fs.existsSync(dir) ? fs.readdirSync(dir).filter((f) => f.endsWith('.json')) : []
const load = (prefix: string): Json[] =>
  files
    .filter((f) => f.startsWith(prefix))
    .map((f) => JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')) as Json)
    .sort((a, b) => Number(a['revision']) - Number(b['revision']) || Number(a['period']) - Number(b['period']))
const row = (cells: unknown[]): string => `| ${cells.map((c) => String(c)).join(' | ')} |`
const out: string[] = []
const greens = load('green-')
if (greens.length > 0) {
  out.push('### Reference green', '', row(['Revision', 'Period', 'Backend', 'Clauses', 'Sequences', 'Steps', 'Played', 'Skipped', 'Green', 'Failed', 'Incomplete', 'Clauses not verified by a screen', 'Duration (s)', 'ms/step']), row(Array(14).fill('---')))
  for (const g of greens) {
    const steps = Number(g['steps'])
    out.push(
      row([
        `R${String(g['revision'])}`,
        `P${String(g['period'])}`,
        g['backend'],
        g['clauses'],
        `${String(g['sequences'])}${g['sequences_per_clause'] !== 'all' && g['sequences_per_clause'] !== undefined ? ` of ${String(g['sequences_available'])}` : ''}`,
        steps,
        g['steps_played'],
        g['steps_skipped'],
        g['green'] === true ? 'yes' : 'NO',
        g['failed'],
        g['incomplete'],
        (g['clauses_not_verified_by_a_screen'] as string[]).join(' ') || '—',
        Math.round(Number(g['duration_ms']) / 1000),
        Math.round(Number(g['duration_ms']) / Math.max(1, steps)),
      ]),
    )
  }
  out.push('')
}
const mutants = load('mutants-')
if (mutants.length > 0) {
  out.push('### Model deprived of one clause', '', row(['Revision', 'Period', 'Clause', 'Sequences', 'Detected', 'Kind', 'Duration (s)', 'Why not']), row(Array(8).fill('---')))
  let tried = 0
  let detected = 0
  for (const m of mutants) {
    for (const r of m['results'] as Json[]) {
      tried += 1
      if (r['detected'] === true) detected += 1
      const verdicts = r['verdicts'] as Json[]
      const failing = verdicts.find((v) => v['passed'] === false)
      const why = r['detected'] === true ? '' : verdicts.every((v) => v['lastStepUnverified'] === true || v['incomplete'] !== undefined) ? 'last step has no screen' : 'gap not visible on the screens played'
      out.push(row([`R${String(m['revision'])}`, `P${String(m['period'])}`, r['clause'], r['sequences'], r['detected'] === true ? 'yes' : 'NO', failing?.['kind'] ?? '—', Math.round(Number(r['duration_ms']) / 1000), why]))
    }
  }
  out.push('', `Detected: ${String(detected)} of ${String(tried)}.`, '')
}
const defects = load('defects-')
if (defects.length > 0) {
  out.push('### Injected UI defects', '', row(['Revision', 'Period', 'Defect', 'Detected', 'Kind', 'Sequences played', 'Symptom']), row(Array(7).fill('---')))
  for (const d of defects) for (const r of d['results'] as Json[]) out.push(row([`R${String(d['revision'])}`, `P${String(d['period'])}`, r['defect'], r['detected'] === true ? 'yes' : 'NO', r['kind'] ?? '—', r['sequences_played'], String(r['symptom'] ?? '').replace(/\|/g, '/')]))
  out.push('')
}
const det = load('determinism-')
if (det.length > 0) {
  out.push('### Determinism', '', row(['Revision', 'Period', 'Verdicts compared', 'Of which failing', 'Identical']), row(Array(5).fill('---')))
  for (const d of det) out.push(row([`R${String(d['revision'])}`, `P${String(d['period'])}`, d['verdicts_compared'], d['failing_verdicts_compared'], d['identical'] === true ? 'yes' : 'NO']))
  out.push('')
}
process.stdout.write(`${out.join('\n')}\n`)
