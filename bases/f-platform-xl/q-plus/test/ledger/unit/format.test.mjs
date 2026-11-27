import { test } from 'node:test';
import assert from 'node:assert/strict';
import { formatCentsAsUnits } from '../../../src/modules/ledger/format/money.mjs';
import { escapeCsvJournalField } from '../../../src/modules/ledger/format/csv-journal.mjs';
import { spacePadded, zeroPadded, compactDate, blankField } from '../../../src/modules/ledger/format/fixed-width.mjs';
import { journalJsonString, journalJsonNullable } from '../../../src/modules/ledger/format/json-journal.mjs';
import { paginateSorted } from '../../../src/modules/ledger/reports/pagination.mjs';
import { debitPart, creditPart } from '../../../src/modules/ledger/reports/trial-balance-summary.mjs';

test('money: cents rendered as units', () => {
  assert.equal(formatCentsAsUnits(120050), '1200.50');
  assert.equal(formatCentsAsUnits(5), '0.05');
  assert.equal(formatCentsAsUnits(1000000), '10000.00');
  assert.equal(formatCentsAsUnits(100000000000), '1000000000.00');
});

test('csv escaping only for comma and quote', () => {
  assert.equal(escapeCsvJournalField('a b'), 'a b');
  assert.equal(escapeCsvJournalField('a,b'), '"a,b"');
  assert.equal(escapeCsvJournalField('a"b'), '"a""b"');
});

test('fixed width helpers', () => {
  assert.equal(zeroPadded(42, 5), '00042');
  assert.equal(spacePadded('ab', 4), 'ab  ');
  assert.equal(spacePadded('😀😀😀', 2), '😀😀');
  assert.equal(compactDate('2026-02-10'), '20260210');
  assert.equal(blankField(3), '   ');
});

test('json strings escape only quote and backslash', () => {
  assert.equal(journalJsonString('a"b\\c/é'), '"a\\"b\\\\c/é"');
  assert.equal(journalJsonNullable(null), 'null');
});

test('pagination', () => {
  const keyOf = (n) => String(n);
  assert.deepEqual(paginateSorted([1, 2, 3], { isAfterCursor: null, limit: 2, keyOf }), { items: [1, 2], nextCursor: '2' });
  assert.deepEqual(paginateSorted([1, 2, 3], { isAfterCursor: (n) => n > 1, limit: 2, keyOf }), { items: [2, 3], nextCursor: null });
  assert.deepEqual(paginateSorted([1, 2, 3], { isAfterCursor: (n) => n > 5, limit: 2, keyOf }), { items: [], nextCursor: null });
});

test('balance parts', () => {
  assert.equal(debitPart(-3), 0);
  assert.equal(creditPart(-3), 3);
  assert.equal(creditPart(4), 0);
});
