// The English contract of each of the 24 periods is structurally identical to the frozen contract: once the textual
// fields are blanked on both sides, the two serialisations are byte-for-byte equal.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import { test } from 'node:test'

import { OPENAPI_TEXT_KEYS, OPENAPI_TOPIC_TEXT_KEYS, openapiEn, openapiEnText } from '../dist/index.js'

const root = new URL('../../../acceptance/reference-platform-net/', import.meta.url)
const frozenText = (n) => fs.readFileSync(new URL(`contracts/P${String(n).padStart(2, '0')}.openapi.json`, root), 'utf8')

/** Replaces every textual value by a placeholder; collects the (key, value) pairs it blanked. */
function blank(v, key = '', inTopics = false, seen = []) {
  if (Array.isArray(v)) return v.map((x) => blank(x, key, inTopics, seen))
  if (v !== null && typeof v === 'object') {
    const out = {}
    for (const [k, x] of Object.entries(v)) out[k] = blank(x, k, inTopics || k === 'x-bench-topics', seen)
    return out
  }
  if (typeof v === 'string' && (OPENAPI_TEXT_KEYS.includes(key) || (inTopics && OPENAPI_TOPIC_TEXT_KEYS.includes(key)))) {
    seen.push([key, v])
    return '<text>'
  }
  return v
}

test('24 periods: byte-identical to the frozen contract outside the textual fields', () => {
  for (let n = 1; n <= 24; n += 1) {
    const frText = frozenText(n)
    const fr = JSON.parse(frText)
    // The frozen file is exactly JSON.stringify(doc, null, 2) + '\n', so the same serialisation can be compared.
    assert.equal(`${JSON.stringify(fr, null, 2)}\n`, frText, `P${n}: frozen file formatting`)
    const frSeen = []
    const enSeen = []
    const a = `${JSON.stringify(blank(fr, '', false, frSeen), null, 2)}\n`
    const b = `${JSON.stringify(blank(JSON.parse(openapiEnText(n)), '', false, enSeen), null, 2)}\n`
    assert.equal(b, a, `P${n}`)
    assert.equal(enSeen.length, frSeen.length, `P${n}`)
    assert.ok(frSeen.length > 10)
    // Every textual field was actually translated (the only value equal in both languages has no French word).
    frSeen.forEach(([key, value], i) => {
      if (value === '{ at, tenant, actor?, version?, args: { import_id, rows } }') assert.equal(enSeen[i][1], value)
      else assert.notEqual(enSeen[i][1], value, `P${n} ${key}: ${value}`)
    })
  }
})

test('the frozen contracts are untouched: their checksums are those of MANIFEST.json', () => {
  const manifest = JSON.parse(fs.readFileSync(new URL('MANIFEST.json', root), 'utf8'))
  for (let n = 1; n <= 24; n += 1) {
    const rel = `contracts/P${String(n).padStart(2, '0')}.openapi.json`
    const entry = manifest.files.find((f) => f.path === rel)
    assert.equal(createHash('sha256').update(fs.readFileSync(new URL(rel, root))).digest('hex'), entry.sha256, rel)
  }
})

test('error codes, operation ids, routes and parameter names are those of the frozen contract', () => {
  for (const n of [1, 13, 24]) {
    const fr = JSON.parse(frozenText(n))
    const en = openapiEn(n)
    assert.deepEqual(Object.keys(en.paths), Object.keys(fr.paths))
    for (const [p, item] of Object.entries(fr.paths)) {
      for (const [m, op] of Object.entries(item)) {
        assert.equal(en.paths[p][m].operationId, op.operationId)
        // The codes listed in a refusal description are kept verbatim.
        for (const [status, r] of Object.entries(op.responses ?? {})) {
          const codes = (s) => (s.match(/\b[A-Z]+(?:_[A-Z]+)*\b/g) ?? []).filter((c) => c.length > 3 && c !== 'PLATFORM')
          assert.deepEqual(codes(en.paths[p][m].responses[status].description), codes(r.description), `${p} ${m} ${status}`)
        }
      }
    }
  }
})

test('the English contract contains no French', () => {
  for (let n = 1; n <= 24; n += 1) {
    const seen = []
    blank(openapiEn(n), '', false, seen)
    for (const [key, value] of seen) {
      assert.doesNotMatch(value, /[àâçéèêëîïôùûü]/i, `${key}: ${value}`)
      assert.doesNotMatch(value, /\b(?:le|la|les|des|une|du|de|est|sont|pour|dans|sans|sinon|ou|celui|aucun|periode|requete|reponse|refus|locataire)\b/i, `${key}: ${value}`)
    }
  }
})

test('with a step label the contract names no period', () => {
  const doc = openapiEn(7, { label: 'T09' })
  assert.equal(doc.info.version, 'T09')
  assert.doesNotMatch(JSON.stringify(doc.info), /\bP\d+\b|period/i)
  // Outside `info`, the labelled contract is the plain English one.
  const plain = openapiEn(7)
  assert.deepEqual({ ...doc, info: null }, { ...plain, info: null })
})
