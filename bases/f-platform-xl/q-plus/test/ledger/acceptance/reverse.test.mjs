import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, line, seedAccounts, seedDocScenario } from '../support/ledger-harness.mjs';

const T14 = '2026-03-02T10:00:14Z';

test('reverse_entry: documented example', () => {
  const h = createHarness();
  seedAccounts(h);
  h.call('create_entry', { org: 'acme', entry_id: 'E1', date: '2026-01-05', memo: 'Apport, initial', post: true, lines: [line('512', 'debit', 1000000), line('101', 'credit', 1000000)] });
  h.call('create_entry', { org: 'acme', entry_id: 'E2', date: '2026-02-10', memo: 'Facture "F-12"', post: true, lines: [line('512', 'debit', 120050, 'Client Durand'), line('706', 'credit', 120050)] });
  h.call('create_entry', { org: 'acme', entry_id: 'E3', date: '2026-02-15', post: true, lines: [line('606', 'debit', 4500), line('401', 'credit', 4500)] });
  const r = h.call('reverse_entry', { org: 'acme', entry_id: 'E2', reversal_id: 'R2' }, T14);
  assert.deepEqual(r, {
    ok: true,
    entry: {
      entry_id: 'R2', status: 'posted', number: 4, date: '2026-03-02', period: '2026-03', memo: 'Extourne de E2',
      lines: [
        { line: 1, account: '512', side: 'credit', amount: 120050, label: 'Client Durand' },
        { line: 2, account: '706', side: 'debit', amount: 120050, label: '' },
      ],
      debit_total: 120050, credit_total: 120050, balanced: true,
      created_at: T14, updated_at: T14, posted_at: T14, reverses: 'E2', reversed_by: null,
    },
    original: {
      entry_id: 'E2', status: 'posted', number: 2, date: '2026-02-10', memo: 'Facture "F-12"',
      debit_total: 120050, credit_total: 120050, line_count: 2, reverses: null, reversed_by: 'R2',
    },
  });
  assert.equal(h.call('get_entry', { org: 'acme', entry_id: 'E2' }).entry.updated_at, T14);
});

test('reverse_entry: CONFLICT when replayed, FAILED_PRECONDITION on a reversal', () => {
  const h = seedDocScenario(createHarness());
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'E2', reversal_id: 'R2b' }).error, 'CONFLICT');
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'R2', reversal_id: 'R3' }).error, 'FAILED_PRECONDITION');
});

test('reverse_entry: explicit date and memo', () => {
  const h = seedDocScenario(createHarness());
  const r = h.call('reverse_entry', { org: 'acme', entry_id: 'E3', reversal_id: 'R3', date: '2026-02-20', memo: ' fix ' });
  assert.deepEqual([r.entry.date, r.entry.memo, r.entry.number], ['2026-02-20', 'fix', 5]);
});

test('reverse_entry: INVALID_ARGUMENT, NOT_FOUND, ALREADY_EXISTS', () => {
  const h = seedDocScenario(createHarness());
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'E3' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'E3', reversal_id: 'R', date: null }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'NOPE', reversal_id: 'E1' }).error, 'NOT_FOUND');
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'E3', reversal_id: 'E3' }).error, 'ALREADY_EXISTS');
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'E3', reversal_id: 'E1' }).error, 'ALREADY_EXISTS');
});

test('reverse_entry: FAILED_PRECONDITION for a draft, OUT_OF_RANGE for an earlier date', () => {
  const h = seedDocScenario(createHarness());
  h.call('create_entry', { org: 'acme', entry_id: 'D', date: '2026-02-20', lines: [line('512', 'debit', 1), line('101', 'credit', 1)] });
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'D', reversal_id: 'RD' }).error, 'FAILED_PRECONDITION');
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'E3', reversal_id: 'R3', date: '2026-02-14' }).error, 'OUT_OF_RANGE');
});

test('reverse_entry: FAILED_PRECONDITION for a closed period and an archived account', () => {
  const h = seedDocScenario(createHarness());
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'E1', reversal_id: 'R1', date: '2026-01-31' }).error, 'FAILED_PRECONDITION');
  h.call('create_account', { org: 'acme', code: '707', name: 'Ventes', type: 'revenue' });
  h.call('create_entry', { org: 'acme', entry_id: 'V', date: '2026-02-20', post: true, lines: [line('512', 'debit', 9), line('707', 'credit', 9)] });
  h.call('create_entry', { org: 'acme', entry_id: 'W', date: '2026-02-21', post: true, lines: [line('707', 'debit', 9), line('512', 'credit', 9)] });
  assert.equal(h.call('update_account', { org: 'acme', code: '707', status: 'archived' }).ok, true);
  assert.equal(h.call('reverse_entry', { org: 'acme', entry_id: 'V', reversal_id: 'RV' }).error, 'FAILED_PRECONDITION');
  assert.equal(h.call('status', { org: 'acme' }).next_number, 7);
});
