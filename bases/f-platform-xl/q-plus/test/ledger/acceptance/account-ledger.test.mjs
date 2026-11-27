import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, line, seedDocScenario } from '../support/ledger-harness.mjs';

const QUERY = { org: 'acme', account: '512', from: '2026-02-01', to: '2026-03-31', limit: 1 };

test('account_ledger: documented example, two pages', () => {
  const h = seedDocScenario(createHarness());
  assert.deepEqual(h.call('account_ledger', QUERY), {
    ok: true, account: '512', from: '2026-02-01', to: '2026-03-31', opening: 1000000,
    total_debit: 120050, total_credit: 120050, closing: 1000000,
    rows: [{ date: '2026-02-10', entry_id: 'E2', number: 2, line: 1, memo: 'Facture "F-12"', label: 'Client Durand', debit: 120050, credit: 0, balance: 1120050 }],
    next_cursor: '2026-02-10~2~1',
  });
  const next = h.call('account_ledger', { ...QUERY, cursor: '2026-02-10~2~1' });
  assert.deepEqual(next.rows, [{ date: '2026-03-02', entry_id: 'R2', number: 4, line: 1, memo: 'Extourne de E2', label: 'Client Durand', debit: 0, credit: 120050, balance: 1000000 }]);
  assert.equal(next.next_cursor, null);
  assert.equal(next.opening, 1000000);
});

test('account_ledger: sorts by date, number and line; archived accounts stay readable', () => {
  const h = seedDocScenario(createHarness());
  h.call('create_entry', { org: 'acme', entry_id: 'M', date: '2026-02-10', post: true, lines: [line('606', 'debit', 3), line('606', 'credit', 3)] });
  const r = h.call('account_ledger', { org: 'acme', account: '606', from: '2026-02-01', to: '2026-02-28' });
  assert.deepEqual(r.rows.map((x) => [x.entry_id, x.line, x.balance]), [['M', 1, 3], ['M', 2, 0], ['E3', 1, 4500]]);
  const page = h.call('account_ledger', { org: 'acme', account: '606', from: '2026-02-01', to: '2026-02-28', cursor: '2026-02-10~5~1' });
  assert.deepEqual(page.rows.map((x) => [x.entry_id, x.line]), [['M', 2], ['E3', 1]]);
  const later = h.call('account_ledger', { org: 'acme', account: '606', from: '2026-02-01', to: '2026-02-28', cursor: '2026-02-11~1~1' });
  assert.deepEqual(later.rows.map((x) => x.entry_id), ['E3']);
});

test('account_ledger: INVALID_ARGUMENT for malformed cursors and limits', () => {
  const h = seedDocScenario(createHarness());
  for (const cursor of ['2026-02-10~02~1', '2026-02-10~2~100', '2026-02-10~0~1', '2026-02-30~2~1', '2026-02-10~2', 7]) {
    assert.equal(h.call('account_ledger', { ...QUERY, cursor }).error, 'INVALID_ARGUMENT', String(cursor));
  }
  assert.equal(h.call('account_ledger', { ...QUERY, limit: 201 }).error, 'INVALID_ARGUMENT');
});

test('account_ledger: NOT_FOUND before OUT_OF_RANGE', () => {
  const h = seedDocScenario(createHarness());
  assert.equal(h.call('account_ledger', { ...QUERY, account: '999', from: '2026-04-01' }).error, 'NOT_FOUND');
  assert.equal(h.call('account_ledger', { ...QUERY, from: '2026-04-01' }).error, 'OUT_OF_RANGE');
});
