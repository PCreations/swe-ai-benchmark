// Mechanical fidelity check, on all 98 clause texts and all clarifications: numbers, operators, function names, error
// codes, snake_case identifiers, clause / period / question references, quoted literals and brackets are the same in
// the French source and in the English translation (see src/fidelity.ts for the exact rules).
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { clauseClarificationsEn, clauseTextEn, compareInvariants, sourceClauses } from '../dist/index.js'

// The only accepted differences: a French WORD that happens to be spelled like a contract identifier ("date" for
// « daté » / « date de », "reserve" for « réservé », all written without accents in the source). The English uses
// "dated" / "dates from" / "reserved", so the identifier count legitimately drops.
const FRENCH_HOMOGRAPHS = new Set([
  'P14.R1|date', // « chacun date par le at de l'operation »
  'P14.R4/Q18|date', // « la charge date d'un mois passé »
  'P17.R1|reserve', // « l'identifiant reste reserve »
  'P18.R1/Q38|date', // « date de at »
  'P22.R2|date', // « un mouvement de portefeuille date de expires_at »
  'P22.R2/Q38|date', // « un debit de credits date de l'effacement »
  'P23.R3|date', // « date de l'operation »
])

// Two glosses the independent review asked for are undone before comparing, so that the comparison stays strict on
// everything else: the role gloss "an actor with role 'member'" (French: « member »), and, in P23.R3 only, the gloss
// "(A > 0)" after "a non-free booking" (French: « une reservation payante »; the clause defines the free case as A = 0).
const withoutGlosses = (where, en) => {
  const t = en.replaceAll("an actor with role 'member'", 'member').replaceAll("actor with role 'member'", 'actor member')
  return where === 'P23.R3' ? t.replace('a non-free booking (A > 0),', 'a non-free booking,') : t
}

const unexpected = (where, diffs) => diffs.filter((d) => !(d.category.startsWith('single-word identifier') && FRENCH_HOMOGRAPHS.has(`${where}|${d.token}`)))

test('clause texts: no difference in language-independent content (98 clauses)', () => {
  const failures = []
  let n = 0
  for (const c of sourceClauses()) {
    n += 1
    const d = unexpected(c.id, compareInvariants(c.text, withoutGlosses(c.id, clauseTextEn(c.id))))
    if (d.length > 0) failures.push({ clause: c.id, differences: d })
  }
  assert.equal(n, 98)
  assert.deepEqual(failures, [])
})

test('clarifications: no difference in language-independent content', () => {
  const failures = []
  for (const c of sourceClauses()) {
    const en = clauseClarificationsEn(c.id)
    ;(c.precisions ?? []).forEach((p, i) => {
      const d = unexpected(`${c.id}/${p.question}`, compareInvariants(p.texte, withoutGlosses(`${c.id}/${p.question}`, en[i].text)))
      if (d.length > 0) failures.push({ clause: c.id, question: p.question, differences: d })
    })
  }
  assert.deepEqual(failures, [])
})

test('the checker does detect an altered quantity, operator, code, identifier or reference', () => {
  const fr = "seats > capacity -> GROUP_TOO_LARGE (controle place apres SLOT_CLOSED) ; floor((brut x taux + 5000) / 10000) ; P6.R1 ; de 1 a 100 000 000 ; 'USD'"
  const en = "seats > capacity -> GROUP_TOO_LARGE (check placed after SLOT_CLOSED); floor((gross x rate + 5000) / 10000); P6.R1; from 1 to 100,000,000; 'USD'"
  assert.deepEqual(compareInvariants(fr, en), [])
  const cat = (e) => compareInvariants(fr, e).map((d) => d.category)
  assert.ok(cat(en.replace('5000', '500')).includes('number'))
  assert.ok(cat(en.replace('100,000,000', '10,000,000')).includes('number'))
  assert.ok(cat(en.replace('seats >', 'seats >=')).includes('operator'))
  assert.ok(cat(en.replace('SLOT_CLOSED', 'SLOT_FULL')).includes('error code'))
  assert.ok(cat(en.replace('floor', 'ceil')).includes('function'))
  assert.ok(cat(en.replace('P6.R1', 'P6.R2')).includes('clause reference'))
  assert.ok(cat(en.replace("'USD'", "'EUR'")).includes('quoted literal'))
  assert.ok(cat(en.replace('seats > capacity', 'places > capacity')).some((c) => c.startsWith('single-word identifier')))
  assert.ok(compareInvariants('amount_cents = 0 ; deux fois', 'amount_cent = 0; three times').length >= 2)
})
