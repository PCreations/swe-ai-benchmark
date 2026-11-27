import { test } from 'node:test';
import assert from 'node:assert/strict';
import { isValidDate, isValidPeriod, isLeapYear, daysInMonth } from '../../../src/modules/ledger/validation/calendar.mjs';
import { normalizeFreeText, trimTextEdges } from '../../../src/modules/ledger/validation/free-text.mjs';
import { parseArguments, requireAnyOf } from '../../../src/modules/ledger/validation/arg-parser.mjs';
import { entryCursorRule, ledgerCursorRule, formatEntryCursor, formatLedgerCursor } from '../../../src/modules/ledger/validation/cursor-rules.mjs';
import { integerRule, booleanRule, orgRule } from '../../../src/modules/ledger/validation/rules.mjs';
import { isPlainObject, countCodePoints, hasOwnField } from '../../../src/modules/ledger/validation/value-guards.mjs';
import { linesRule } from '../../../src/modules/ledger/validation/line-rules.mjs';
import { LedgerError } from '../../../src/modules/ledger/errors/ledger-error.mjs';

const rejects = (fn) => assert.throws(fn, (e) => e instanceof LedgerError && e.code === 'INVALID_ARGUMENT');

test('calendar: leap years and month lengths', () => {
  assert.equal(isLeapYear(2000), true);
  assert.equal(isLeapYear(2100), false);
  assert.equal(isLeapYear(2024), true);
  assert.equal(daysInMonth(2023, 2), 28);
  assert.equal(daysInMonth(2024, 2), 29);
  assert.equal(daysInMonth(2024, 4), 30);
});

test('calendar: dates and periods within 2000..2099', () => {
  assert.equal(isValidDate('2024-02-29'), true);
  assert.equal(isValidDate('2023-02-29'), false);
  assert.equal(isValidDate('2100-01-01'), false);
  assert.equal(isValidDate('2026-00-10'), false);
  assert.equal(isValidDate('2026-1-10'), false);
  assert.equal(isValidDate(20260110), false);
  assert.equal(isValidPeriod('2099-12'), true);
  assert.equal(isValidPeriod('1999-12'), false);
  assert.equal(isValidPeriod('2026-00'), false);
  assert.equal(isValidPeriod(null), false);
});

test('free text: trims only SP HT LF CR, applies NFC, refuses controls', () => {
  assert.equal(trimTextEdges('\t\n a \r '), 'a');
  assert.equal(normalizeFreeText(' a ', 0, 10), ' a ');
  assert.equal(normalizeFreeText('  ', 0, 10), '');
  assert.equal(normalizeFreeText('Å', 1, 1), 'Å');
  rejects(() => normalizeFreeText('a\u007fb', 0, 10));
  rejects(() => normalizeFreeText('a\nb', 0, 10));
  rejects(() => normalizeFreeText('\udc00', 0, 10));
  rejects(() => normalizeFreeText(5, 0, 10));
  rejects(() => normalizeFreeText('', 1, 10));
});

test('arg parser: object, unknown, missing, null optional, defaults, refine', () => {
  const schema = { required: { org: orgRule }, optional: { n: integerRule(1, 3), b: booleanRule }, defaults: { n: 2 }, refine: () => {} };
  assert.deepEqual(parseArguments({ org: 'a' }, schema), { org: 'a', n: 2 });
  assert.deepEqual(parseArguments({ org: 'a', n: 3, b: true }, schema), { org: 'a', n: 3, b: true });
  rejects(() => parseArguments(Object.create({ org: 'a' }), schema));
  rejects(() => parseArguments({ org: 'a', z: 1 }, schema));
  rejects(() => parseArguments({}, schema));
  rejects(() => parseArguments({ org: 'a', n: null }, schema));
  rejects(() => parseArguments({ org: 'a', b: 0 }, schema));
  rejects(() => parseArguments({ org: 'a' }, { ...schema, refine: requireAnyOf(['b']) }));
  rejects(() => parseArguments(JSON.parse('{"org":"a","__proto__":1}'), schema));
});

test('guards: plain objects, code points, own fields', () => {
  assert.equal(isPlainObject(Object.create(null)), true);
  assert.equal(isPlainObject(new Date(0)), false);
  assert.equal(isPlainObject([]), false);
  assert.equal(countCodePoints('a😀'), 2);
  assert.equal(hasOwnField({ hasOwnProperty: 1 }, 'hasOwnProperty'), true);
});

test('cursors: parse and format round trip', () => {
  assert.deepEqual(entryCursorRule('2026-02-10~E2'), { date: '2026-02-10', entryId: 'E2' });
  assert.equal(formatEntryCursor('2026-02-10', 'E2'), '2026-02-10~E2');
  assert.deepEqual(ledgerCursorRule('2026-02-10~999999999~99'), { date: '2026-02-10', number: 999999999, line: 99 });
  assert.equal(formatLedgerCursor('2026-02-10', 2, 1), '2026-02-10~2~1');
  rejects(() => ledgerCursorRule('2026-02-10~1000000000~1'));
  rejects(() => entryCursorRule('~E2'));
});

test('lines rule keeps order and defaults labels', () => {
  const lines = linesRule([{ account: '512', side: 'debit', amount: 1 }, { account: '101', side: 'credit', amount: 1, label: ' x ' }]);
  assert.deepEqual(lines, [
    { account: '512', side: 'debit', amount: 1, label: '' },
    { account: '101', side: 'credit', amount: 1, label: 'x' },
  ]);
});
