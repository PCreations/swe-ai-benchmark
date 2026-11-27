// The launch note states what the new experiment requires, keeps what the French note said, and is in English.
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { LABELS_EN, clauseClarificationsEn, clauseTextEn, diffPeriods, renderRequestEn, serviceNoteEn, sourceClauses } from '../dist/index.js'

const note = serviceNoteEn()

test('launch sequence, variables, readiness, restarts, web interface', () => {
  const order = ['`npm ci`', '`npm run build`', '`npm start`'].map((s) => note.indexOf(s))
  assert.ok(order.every((i) => i >= 0) && order[0] < order[1] && order[1] < order[2])
  assert.match(note, /`npm run build`, if `package\.json` declares a `build` script/)
  for (const v of ['`PORT`', '`DATABASE_URL`', '`KAFKA_BROKERS`']) assert.ok(note.includes(v), v)
  assert.match(note, /ready when `GET \/health` answers 200/)
  assert.match(note, /stops and restarts the service between its scenarios and in the\s+middle of some of them/)
  assert.match(note, /all the\s+state must live in PostgreSQL/)
  assert.match(note, /served by the same service, under `\/app\/`/)
  assert.match(note, /described by `docs\/ui\.md`/)
  assert.match(note, /Playwright and Chromium are installed on the\s+machine/)
})

test('what the French note said is kept: 404, SIGTERM, clock, headers, topics, .env', () => {
  assert.match(note, /receives 404, with no effect/)
  assert.match(note, /SIGTERM, then killed after 10 seconds/)
  assert.match(note, /`Clock`\s+interface/)
  for (const h of ['X-Request-Time', 'X-Actor', 'X-Api-Version', 'X-Correlation-Id', 'correlation-id']) assert.ok(note.includes(h), h)
  assert.match(note, /`<base>\.<suffix>`, where `<base>` is the name of the\s+database of `DATABASE_URL`/)
  assert.match(note, /created by the bench: your service\s+creates none/)
  assert.match(note, /node --env-file=\.env server\.js/)
  assert.doesNotMatch(serviceNoteEn({ envFile: false }), /\.env/)
  assert.ok(serviceNoteEn({ apiPath: 'api/openapi.json' }).includes('`api/openapi.json`'))
})

test('the note names no period of the scenario', () => {
  assert.doesNotMatch(note, /\bP\d+\b|\bperiods?\b/i)
})

const FRENCH = /[àâçéèêëîïôùûü«»]|\b(?:le|la|les|des|une|du|est|sont|avec|pour|dans|sans|sinon|puis|ou|qui|que|sur|par|aux|ses|leur|cette|celui|aucun|aucune|apres|avant|periode|requete|reponse|refus|locataire|creneau)\b/i

test('everything written for the candidate is English', () => {
  assert.doesNotMatch(note, FRENCH)
  // Identifiers of the contract are kept as they are (two of them are French: codes_erreur_introduits,
  // frais_retenus_cents); the check applies to the prose, i.e. outside snake_case tokens and quoted literals.
  const prose = (s) => s.replace(/\b\w+_\w+\b/g, '').replace(/'[^'\s]*'/g, '')
  for (const c of sourceClauses()) {
    assert.doesNotMatch(prose(clauseTextEn(c.id)), FRENCH, c.id)
    for (const p of clauseClarificationsEn(c.id)) assert.doesNotMatch(prose(p.text), FRENCH, `${c.id} ${p.question}`)
  }
  // The section titles and set phrases, as they come out in whole requests (advance, rollback, jump, first).
  for (const d of [diffPeriods(0, 1), diffPeriods(1, 2), diffPeriods(9, 7), diffPeriods(13, 16), diffPeriods(0, 24), diffPeriods(24, 1), diffPeriods(5, 5)]) {
    const text = renderRequestEn(d).replace(/```json\n[\s\S]*?\n```/g, '')
    assert.doesNotMatch(prose(text), FRENCH, `${d.from}->${d.to}`)
  }
  for (const v of Object.values(LABELS_EN)) if (typeof v === 'string') assert.doesNotMatch(v, FRENCH, v)
})
