import { test } from 'node:test';
import assert from 'node:assert/strict';
import { canonicalize, canonicalInteger, escapeCanonicalCharacter } from '../../../src/modules/audit/chain/canonical-json.mjs';
import { canonicalEventText, computeEventHash } from '../../../src/modules/audit/chain/event-hash.mjs';
import { daysFromCivil, civilFromDays, instantToEpochSeconds, epochSecondsToInstant, subtractDays } from '../../../src/modules/audit/domain/civil-time.mjs';
import { isValidInstant, monthLength } from '../../../src/modules/audit/validation/instant.mjs';
import { compareByCodePoints } from '../../../src/modules/audit/domain/compare.mjs';
import { HASH1, HASH2 } from '../support/audit-harness.mjs';

const EVENT2 = {
  seq: 2, at: '2026-01-10T08:05:00Z', actor: 'alice', action: 'invoice.update', severity: 'warning',
  target_type: 'invoice', target_id: 'F-12', event_id: 'ev-1',
  data: { total: 120050, note: 'ligne\t"1"', paid: false, ref: null }, prev_hash: HASH1,
};

test('canonical text of the documented event 2', () => {
  assert.equal(canonicalEventText(EVENT2, 'acme'),
    `{"action":"invoice.update","actor":"alice","at":"2026-01-10T08:05:00Z","data":{"note":"ligne\\t\\"1\\"","paid":false,"ref":null,"total":120050},"event_id":"ev-1","org":"acme","prev_hash":"${HASH1}","seq":2,"severity":"warning","target_id":"F-12","target_type":"invoice"}`);
  assert.equal(computeEventHash(EVENT2, 'acme'), HASH2);
});

test('canonical form matches sorted JSON.stringify on many values', () => {
  const samples = [
    null, true, 0, -15, 9007199254740991, '', 'a"b\\c', '\u0000\u0008\u0009\u000a\u000b\u000c\u000d\u001b\u001f',
    '\u007f  é😀', [], [1, 'x', [null]], { b: 1, a: { d: [], c: '' } },
  ];
  const sortedStringify = (v) => JSON.stringify(v, (_k, x) => (x && typeof x === 'object' && !Array.isArray(x)
    ? Object.fromEntries(Object.keys(x).sort().map((k) => [k, x[k]])) : x));
  for (const value of samples) {
    assert.equal(canonicalize(value), sortedStringify(value));
  }
  assert.equal(canonicalize(-0), '0');
  assert.equal(escapeCanonicalCharacter('\u001b'), '\\u001b');
  assert.throws(() => canonicalInteger(1.5), TypeError);
});

test('civil time conversions', () => {
  assert.equal(daysFromCivil(1970, 1, 1), 0);
  assert.equal(daysFromCivil(2000, 3, 1), 11017);
  assert.deepEqual(civilFromDays(11016), { year: 2000, month: 2, day: 29 });
  assert.deepEqual(civilFromDays(-1), { year: 1969, month: 12, day: 31 });
  for (const instant of ['2000-01-01T00:00:00Z', '2024-02-29T23:59:59Z', '2099-12-31T12:34:56Z']) {
    assert.equal(epochSecondsToInstant(instantToEpochSeconds(instant)), instant);
  }
  assert.equal(subtractDays('2026-03-01T00:00:00Z', 1), '2026-02-28T00:00:00Z');
  assert.equal(subtractDays('2024-03-01T05:06:07Z', 1), '2024-02-29T05:06:07Z');
  assert.equal(subtractDays('2000-01-05T00:00:00Z', 3650), '1990-01-07T00:00:00Z');
});

test('instant validity', () => {
  assert.equal(isValidInstant('2024-02-29T23:59:59Z'), true);
  assert.equal(isValidInstant('2023-02-29T00:00:00Z'), false);
  assert.equal(isValidInstant('2026-01-01T00:60:00Z'), false);
  assert.equal(isValidInstant('2026-01-01T00:00:60Z'), false);
  assert.equal(isValidInstant('1999-12-31T00:00:00Z'), false);
  assert.equal(isValidInstant('2026-13-01T00:00:00Z'), false);
  assert.equal(isValidInstant('2026-01-01 00:00:00Z'), false);
  assert.equal(isValidInstant(5), false);
  assert.equal(monthLength(2100, 2), 28);
});

test('code point comparison', () => {
  assert.ok(compareByCodePoints('￿', '😀') < 0);
  assert.ok(compareByCodePoints('a', 'ab') < 0);
  assert.equal(compareByCodePoints('x', 'x'), 0);
});
