import { test } from 'node:test';
import assert from 'node:assert/strict';
import { compareCodePoints, sortByTextKey, chainComparators, compareIntegers } from '../../../src/modules/ledger/domain/compare.mjs';
import { previousPeriod, monthDistance, isPeriodClosed, periodOfInstant, dateOfInstant, isWithin } from '../../../src/modules/ledger/domain/periods.mjs';
import { normalSideOf, isIncomeStatementType } from '../../../src/modules/ledger/domain/account-types.mjs';
import { accountsOfLines, oppositeSide, signedAmountOf, invertLine } from '../../../src/modules/ledger/domain/entry-line.mjs';
import { totalsOfLines, addSideTotals, areLinesBalanced } from '../../../src/modules/ledger/domain/entry-totals.mjs';
import { createAccountRecord, applyAccountChanges, changedAccountFields } from '../../../src/modules/ledger/domain/account.mjs';
import { LedgerStore } from '../../../src/modules/ledger/domain/ledger-store.mjs';
import { LedgerError, isLedgerError, toErrorResponse, conflict } from '../../../src/modules/ledger/errors/ledger-error.mjs';
import { isLedgerErrorCode, LEDGER_ERROR_LIST } from '../../../src/modules/ledger/errors/error-codes.mjs';

test('code point comparison differs from UTF-16 order', () => {
  assert.ok(compareCodePoints('401', '4010') < 0);
  assert.ok(compareCodePoints('4010', '411') < 0);
  assert.ok(compareCodePoints('￿', '😀') < 0);
  assert.ok('￿' > '😀');
  assert.equal(compareCodePoints('abc', 'abc'), 0);
  assert.ok(compareCodePoints('ab', 'a') > 0);
  assert.deepEqual(sortByTextKey([{ k: 'b' }, { k: 'a' }], (x) => x.k).map((x) => x.k), ['a', 'b']);
  const cmp = chainComparators(compareIntegers);
  assert.equal(cmp(1, 1), 0);
});

test('periods: arithmetic and lock', () => {
  assert.equal(previousPeriod('2026-01'), '2025-12');
  assert.equal(previousPeriod('2026-12'), '2026-11');
  assert.equal(previousPeriod('2000-01'), '1999-12');
  assert.equal(monthDistance('2024-01', '2025-12'), 23);
  assert.equal(isPeriodClosed(null, '2026-01'), false);
  assert.equal(isPeriodClosed('2026-01', '2026-01'), true);
  assert.equal(isPeriodClosed('2026-01', '2026-02'), false);
  assert.equal(periodOfInstant('2026-03-02T10:00:00Z'), '2026-03');
  assert.equal(dateOfInstant('2026-03-02T10:00:00Z'), '2026-03-02');
  assert.equal(isWithin('2026-02', '2026-01', '2026-02'), true);
});

test('account types and lines', () => {
  assert.equal(normalSideOf('expense'), 'debit');
  assert.equal(normalSideOf('equity'), 'credit');
  assert.equal(isIncomeStatementType('revenue'), true);
  assert.equal(isIncomeStatementType('asset'), false);
  assert.equal(oppositeSide('credit'), 'debit');
  assert.equal(signedAmountOf({ side: 'credit', amount: 5 }), -5);
  assert.deepEqual(invertLine({ account: '1', side: 'debit', amount: 2, label: 'l' }), { account: '1', side: 'credit', amount: 2, label: 'l' });
  assert.deepEqual(accountsOfLines([{ account: '2' }, { account: '1' }, { account: '2' }]), ['2', '1']);
});

test('totals', () => {
  const lines = [{ side: 'debit', amount: 3 }, { side: 'credit', amount: 2 }, { side: 'credit', amount: 1 }];
  assert.deepEqual(totalsOfLines(lines), { debit: 3, credit: 3 });
  assert.equal(areLinesBalanced(lines), true);
  assert.deepEqual(addSideTotals({ debit: 1, credit: 2 }, { debit: 3, credit: 4 }), { debit: 4, credit: 6 });
});

test('account changes', () => {
  const account = createAccountRecord({ code: '512', name: 'B', type: 'asset' }, 't0');
  assert.deepEqual(changedAccountFields(account, { name: 'B', type: 'expense' }), ['type']);
  assert.equal(applyAccountChanges(account, { name: 'B' }, 't1'), false);
  assert.equal(account.updated_at, 't0');
  assert.equal(applyAccountChanges(account, { status: 'archived' }, 't2'), true);
  assert.equal(account.updated_at, 't2');
});

test('store: reads do not create organisations', () => {
  const store = new LedgerStore();
  store.read('a').nextNumber = 9;
  assert.equal(store.read('a').nextNumber, 1);
  store.write('b');
  store.write('a');
  assert.deepEqual(store.organizationIds(), ['a', 'b']);
});

test('errors: typed codes and responses', () => {
  assert.throws(() => new LedgerError('NOPE'), TypeError);
  const error = conflict('x');
  assert.equal(isLedgerError(error), true);
  assert.equal(error.message, 'CONFLICT: x');
  assert.equal(new LedgerError('NOT_FOUND').message, 'NOT_FOUND');
  assert.deepEqual(toErrorResponse(error), { ok: false, error: 'CONFLICT' });
  assert.equal(isLedgerErrorCode('OUT_OF_RANGE'), true);
  assert.equal(LEDGER_ERROR_LIST.length, 7);
});
