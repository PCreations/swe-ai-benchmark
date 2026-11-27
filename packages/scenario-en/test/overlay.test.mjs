// Completeness and freshness of the overlay: every clause of the French source has an English translation, and a
// translation is refused as soon as the French text it was made from changes.
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { TranslationError, clauseClarificationsEn, clauseHeadlineEn, clauseTextEn, sourceClauses, sourceFingerprint, translatedClauseIds, verifyOverlay } from '../dist/index.js'

const data = (f) => JSON.parse(fs.readFileSync(new URL(`../data/${f}`, import.meta.url), 'utf8'))

test('the source has 98 clauses and each has a current English translation', () => {
  const clauses = sourceClauses()
  assert.equal(clauses.length, 98)
  for (const c of clauses) {
    const en = clauseTextEn(c.id)
    assert.ok(en.length > 0, c.id)
    assert.notEqual(en, c.text, `${c.id} is served untranslated`)
    assert.ok(clauseHeadlineEn(c.id).length > 0 && clauseHeadlineEn(c.id).length <= 160)
  }
  assert.deepEqual(verifyOverlay(), [])
})

test('the stored fingerprint of each translation is the SHA-256 of the current French text', () => {
  const stored = data('clauses.en.json').clauses
  for (const c of sourceClauses()) assert.equal(stored[c.id].source_sha256, sourceFingerprint(c.text), c.id)
  assert.deepEqual([...translatedClauseIds()].sort(), sourceClauses().map((c) => c.id).sort())
})

test('every clarification (precision) of every clause has an English translation', () => {
  let n = 0
  for (const c of sourceClauses()) {
    const en = clauseClarificationsEn(c.id)
    assert.equal(en.length, (c.precisions ?? []).length, c.id)
    en.forEach((p, i) => {
      assert.equal(p.question, c.precisions[i].question)
      assert.notEqual(p.text, c.precisions[i].texte)
      n += 1
    })
  }
  assert.equal(n, 112)
})

test('a clause whose French text changed is reported stale', () => {
  const changed = sourceClauses().map((c) => (c.id === 'P7.R3' ? { ...c, text: c.text.replace('5000', '4999') } : c))
  assert.deepEqual(verifyOverlay(changed), [{ kind: 'stale', what: 'clause P7.R3' }])
  // A change of a single character, even whitespace, is enough.
  const spaced = sourceClauses().map((c) => (c.id === 'P1.R1' ? { ...c, text: `${c.text} ` } : c))
  assert.deepEqual(verifyOverlay(spaced), [{ kind: 'stale', what: 'clause P1.R1' }])
})

test('a clause of the source with no translation is reported missing', () => {
  const extra = [...sourceClauses(), { ...sourceClauses()[0], id: 'P25.R1', precisions: [] }]
  assert.deepEqual(verifyOverlay(extra), [{ kind: 'missing', what: 'clause P25.R1' }])
})

test('a translation whose clause left the source is reported orphan', () => {
  const fewer = sourceClauses().filter((c) => c.id !== 'P24.R4')
  assert.deepEqual(verifyOverlay(fewer), [{ kind: 'orphan', what: 'clause P24.R4' }])
})

test('a changed or new French clarification is reported missing', () => {
  const changed = sourceClauses().map((c) => (c.id === 'P5.R3' ? { ...c, precisions: [{ ...c.precisions[0], texte: `${c.precisions[0].texte} Et autre chose.` }] } : c))
  const problems = verifyOverlay(changed)
  assert.equal(problems.length, 1)
  assert.equal(problems[0].kind, 'missing')
  assert.match(problems[0].what, /clarification T70-10 of clause P5\.R3/)
})

test('clauseTextEn refuses an unknown clause', () => {
  assert.throws(() => clauseTextEn('P99.R1'), /unknown clause/)
  assert.ok(TranslationError.prototype instanceof Error)
})
