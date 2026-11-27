// Requests: a one-period advance carries the same information as the French ticket of that period (same rule lists,
// same sections, same examples); differences over jumps and rollbacks are consistent; the text around the rules never
// names a period.
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { platformTicketPath, renderPlatformPeriodDocs } from '../../scenario/dist/index.js'
import {
  activeClauseIds,
  clauseClarificationsMarkdownEn,
  clauseTextEn,
  diffPath,
  diffPeriods,
  renderRequestEn,
  routeKey,
  routesOfPeriod,
  sourceClauses,
  stepKey,
  topicsOfPeriod,
} from '../dist/index.js'

const frenchTicket = (n) => renderPlatformPeriodDocs(n)[platformTicketPath(n)]
const section = (md, title) => {
  const lines = md.split('\n')
  const i = lines.indexOf(title)
  assert.ok(i >= 0, `section ${title}`)
  const out = []
  for (let j = i + 1; j < lines.length && !lines[j].startsWith('## '); j += 1) out.push(lines[j])
  return out
}
const bullets = (lines) => lines.filter((l) => l.startsWith('- '))
const idOf = (l) => /^- (P\d+\.R\d+)/.exec(l)[1]
const blocks = (md) => [...md.matchAll(/```json\n([\s\S]*?)\n```/g)].map((m) => JSON.parse(m[1]))
const clauseSections = (md) => {
  const out = []
  let cur = null
  for (const l of md.split('\n')) {
    const m = /^### (P\d+\.R\d+)( .*)?$/.exec(l)
    if (m) {
      cur = { id: m[1], tag: m[2] ?? '', lines: [] }
      out.push(cur)
    } else if (l.startsWith('## ')) cur = null
    else if (cur) cur.lines.push(l)
  }
  return out.map((s) => ({ id: s.id, tag: s.tag, examples: blocks(s.lines.join('\n')), body: s.lines.join('\n') }))
}

test('one-period advance: same content as the French ticket, for each of the 24 periods', () => {
  for (let n = 1; n <= 24; n += 1) {
    const fr = frenchTicket(n)
    const diff = diffPeriods(n - 1, n, { key: stepKey(n) })
    const en = renderRequestEn(diff)

    // Same rule lists.
    assert.deepEqual(bullets(section(en, '## Rules added')).map(idOf), bullets(section(fr, '## Clauses ajoutées')).map(idOf), `P${n} added`)
    assert.deepEqual(
      bullets(section(en, '## Rules replaced')).map((l) => l.replace(' replaces ', ' remplace ')),
      bullets(section(fr, '## Clauses remplacées')),
      `P${n} replaced`,
    )
    assert.deepEqual(bullets(section(en, '## Rules removed')).map(idOf), bullets(section(fr, '## Clauses retirées')).map(idOf), `P${n} removed`)

    // Same numbers in the summary line.
    const numbers = (s) => (s.match(/\d+/g) ?? []).map(Number)
    const frCounts = numbers(section(fr, '## Ce qui change').join(' ').split('La spécification')[0].replace(/P\d+/g, ''))
    const enCounts = numbers(section(en, '## What changes').join(' ').split('There is no consolidated')[0])
    assert.deepEqual(enCounts, frCounts, `P${n} counts`)

    // Same acceptance sections, in the same order, with the full English text of each rule and the same examples.
    const frSections = clauseSections(fr)
    const enSections = clauseSections(en)
    assert.deepEqual(enSections.map((s) => s.id), frSections.map((s) => s.id), `P${n} sections`)
    enSections.forEach((s, i) => {
      assert.equal(s.tag.replace('replaces', 'remplace'), frSections[i].tag, `${s.id} tag`)
      assert.ok(s.body.includes(clauseTextEn(s.id)), `${s.id} text`)
      const clar = clauseClarificationsMarkdownEn(s.id)
      if (clar !== '') assert.ok(s.body.includes(clar), `${s.id} clarifications`)
      assert.deepEqual(
        s.examples,
        frSections[i].examples.map((e) => ({ request: e.requete, response: e.reponse })),
        `${s.id} examples`,
      )
    })
    // Every entering clause of the period is in the request.
    const before = new Set(activeClauseIds(n - 1))
    assert.deepEqual(enSections.map((s) => s.id).sort(), activeClauseIds(n).filter((id) => !before.has(id)).sort())
  }
})

test('examples are present where the French ticket has some', () => {
  let total = 0
  for (let n = 1; n <= 24; n += 1) total += blocks(renderRequestEn(diffPeriods(n - 1, n))).length
  assert.equal(total, [...Array(24).keys()].reduce((a, i) => a + blocks(frenchTicket(i + 1)).length, 0))
  assert.ok(total > 100)
})

test('options: clarifications and examples can be left out', () => {
  const d = diffPeriods(4, 5)
  assert.match(renderRequestEn(d), /Clarifications:/)
  assert.doesNotMatch(renderRequestEn(d, { clarifications: false }), /Clarifications:/)
  assert.match(renderRequestEn(d), /```json/)
  assert.doesNotMatch(renderRequestEn(d, { examples: false }), /```json/)
})

test('any pair of periods: the difference is consistent with the two rule sets and the two contracts', () => {
  for (let from = 0; from <= 24; from += 1) {
    for (let to = 1; to <= 24; to += 1) {
      const d = diffPeriods(from, to)
      const leaving = new Set(d.leaving.map((s) => s.id))
      const rules = [...activeClauseIds(from).filter((id) => !leaving.has(id)), ...d.entering, ...d.restored.map((r) => r.id)]
      assert.deepEqual(rules.sort(), [...activeClauseIds(to)].sort(), `${from}->${to} rules`)
      assert.deepEqual([...d.active], activeClauseIds(to))
      const removed = new Set(d.routesRemoved.map(routeKey))
      const routes = [...routesOfPeriod(from).map(routeKey).filter((r) => !removed.has(r)), ...d.routesAdded.map(routeKey)]
      assert.deepEqual(routes.sort(), routesOfPeriod(to).map(routeKey).sort(), `${from}->${to} routes`)
      const topics = [...topicsOfPeriod(from).filter((t) => !d.topicsRemoved.includes(t)), ...d.topicsAdded]
      assert.deepEqual(topics.sort(), topicsOfPeriod(to).sort(), `${from}->${to} topics`)
      // A replacement named in the difference is a real chain of `replaces` in the source.
      const replacesOf = new Map(sourceClauses().map((c) => [c.id, c.replaces]))
      const chain = (id, target) => {
        for (let cur = replacesOf.get(id); cur; cur = replacesOf.get(cur)) if (cur === target) return true
        return false
      }
      for (const s of d.leaving) if (s.replacedBy !== null) assert.ok(chain(s.replacedBy, s.id), `${from}->${to} ${s.replacedBy} replaces ${s.id}`)
      for (const r of d.restored) if (r.because !== null) assert.ok(chain(r.because, r.id), `${from}->${to} ${r.because} had replaced ${r.id}`)
      if (to > from) assert.equal(d.restored.length, 0)
      renderRequestEn(d) // renders without throwing
    }
  }
})

test('rollback: clauses become active again because their replacement leaves', () => {
  const d = diffPeriods(9, 7, { key: 'T10' })
  assert.equal(d.kind, 'rollback')
  assert.deepEqual(d.entering, [])
  assert.deepEqual(
    [...d.restored].sort((a, b) => a.id.localeCompare(b.id)),
    [
      { id: 'P5.R1', because: 'P9.R5' },
      { id: 'P7.R4', because: 'P8.R2' },
      { id: 'P7.R5', because: 'P9.R4' }, // through P8.R4, itself replaced by P9.R4
    ],
  )
  assert.ok(d.leaving.every((s) => s.replacedBy === null))
  assert.ok(d.routesRemoved.length > 0)
  const text = renderRequestEn(d)
  assert.match(text, /^# Request T10\n/)
  assert.match(text, /## Rules restored\n\n- P5\.R1 applies again \(P9\.R5, which had replaced it, is withdrawn\)/)
  assert.match(text, /### P7\.R5 \(restored\)/)
  assert.match(text, /it must answer 404, with no effect/)
  assert.match(text, /## Up-to-date examples/)
})

test('jump: a replacement through an intermediate clause is reported once, as a replacement', () => {
  const d = diffPeriods(7, 9)
  assert.equal(d.kind, 'jump')
  assert.equal(d.leaving.find((s) => s.id === 'P7.R5').replacedBy, 'P9.R4')
  assert.equal(d.leaving.find((s) => s.id === 'P7.R4').replacedBy, 'P8.R2')
  const text = renderRequestEn(d)
  assert.match(text, /- P9\.R4 replaces P7\.R5/)
  assert.doesNotMatch(section(text, '## Rules added').join('\n'), /P9\.R4|P8\.R2/)
  assert.doesNotMatch(text, /P8\.R4 —/) // never in force on either side
})

test('path: a clause seen earlier on the path and re-entering is restored, not new', () => {
  const steps = diffPath([1, 2, 3, 2, 5])
  assert.deepEqual(steps.map((s) => s.key), ['T01', 'T02', 'T03', 'T04', 'T05'])
  assert.deepEqual(steps.map((s) => s.kind), ['initial', 'advance', 'advance', 'rollback', 'jump'])
  const last = steps[4]
  assert.deepEqual(last.restored.map((r) => r.id), ['P3.R1', 'P3.R2', 'P3.R3'])
  assert.ok(last.entering.every((id) => /^P[45]\./.test(id)))
})

test('the text around the rules never names a period of the scenario', () => {
  const diffs = [...Array(24).keys()].map((i) => diffPeriods(i, i + 1, { key: stepKey(i + 1) }))
  diffs.push(diffPeriods(9, 7, { key: 'T25' }), diffPeriods(13, 16, { key: 'T26' }), diffPeriods(22, 20, { key: 'T27' }), diffPeriods(0, 6, { key: 'T28' }))
  for (const d of diffs) {
    let text = renderRequestEn(d)
    assert.match(text, new RegExp(`^# Request ${d.key}\n`))
    // Remove what comes from the source itself: example blocks, rule texts, clarifications, then clause ids.
    text = text.replace(/```json\n[\s\S]*?\n```/g, '')
    for (const c of sourceClauses()) {
      text = text.split(clauseTextEn(c.id)).join('')
      for (const line of clauseClarificationsMarkdownEn(c.id).split('\n')) if (line !== '') text = text.split(line).join('')
    }
    // Headlines are prefixes of rule texts: drop the bullet lines' tails and the clause ids.
    text = text.replace(/ — .*$/gm, '').replace(/\bP\d+\.R\d+\b/g, '')
    assert.doesNotMatch(text, /\bP\d+\b/, d.key)
    assert.doesNotMatch(text, /\bperiods?\b/i, d.key)
  }
})
