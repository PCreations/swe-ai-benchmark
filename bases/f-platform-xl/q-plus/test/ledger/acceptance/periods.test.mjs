import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, line, seedAccounts } from '../support/ledger-harness.mjs';

const AT = '2026-03-02T10:00:11Z';

function scenario() {
  const h = createHarness();
  seedAccounts(h);
  h.call('create_entry', { org: 'acme', entry_id: 'E1', date: '2026-01-05', post: true, lines: [line('512', 'debit', 10), line('101', 'credit', 10)] });
  h.call('create_entry', { org: 'acme', entry_id: 'E3', date: '2026-02-15', lines: [line('606', 'debit', 45), line('401', 'credit', 40)] });
  return h;
}

test('close_period: documented example', () => {
  const h = scenario();
  assert.deepEqual(h.call('close_period', { org: 'acme', period: '2026-02' }, AT), { ok: false, error: 'FAILED_PRECONDITION' });
  assert.deepEqual(h.call('close_period', { org: 'acme', period: '2026-01' }, AT),
    { ok: true, closed_through: '2026-01', previously_closed_through: null, posted_entries: 1 });
  assert.equal(h.call('close_period', { org: 'acme', period: '2026-03' }, AT).error, 'FAILED_PRECONDITION');
});

test('close_period: INVALID_ARGUMENT and CONFLICT', () => {
  const h = scenario();
  assert.equal(h.call('close_period', { org: 'acme', period: '2026-13' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('close_period', { org: 'acme', period: '2026-1' }).error, 'INVALID_ARGUMENT');
  h.call('close_period', { org: 'acme', period: '2026-01' });
  assert.equal(h.call('close_period', { org: 'acme', period: '2026-01' }).error, 'CONFLICT');
  assert.equal(h.call('close_period', { org: 'acme', period: '2025-06' }).error, 'CONFLICT');
});

test('close_period: closes skipped months and counts only the newly closed range', () => {
  const h = scenario();
  h.call('post_entry', { org: 'acme', entry_id: 'E3' });
  h.call('update_entry', { org: 'acme', entry_id: 'E3', memo: 'x' });
  h.call('create_entry', { org: 'acme', entry_id: 'E4', date: '2025-11-01', post: true, lines: [line('512', 'debit', 1), line('101', 'credit', 1)] });
  assert.equal(h.call('close_period', { org: 'acme', period: '2025-11' }).posted_entries, 1);
  h.call('update_entry', { org: 'acme', entry_id: 'E3', lines: [line('606', 'debit', 45), line('401', 'credit', 45)] });
  h.call('post_entry', { org: 'acme', entry_id: 'E3' });
  const r = h.call('close_period', { org: 'acme', period: '2026-02' });
  assert.deepEqual(r, { ok: true, closed_through: '2026-02', previously_closed_through: '2025-11', posted_entries: 2 });
  assert.equal(h.call('create_entry', { org: 'acme', entry_id: 'L', date: '2025-12-31', lines: [line('512', 'debit', 1), line('101', 'credit', 1)] }).error, 'FAILED_PRECONDITION');
});

test('reopen_period: only the last closed period, lock moves back one month', () => {
  const h = scenario();
  assert.equal(h.call('reopen_period', { org: 'acme', period: '2026-01' }).error, 'FAILED_PRECONDITION');
  h.call('close_period', { org: 'acme', period: '2026-01' });
  assert.equal(h.call('reopen_period', { org: 'acme', period: '2025-12' }).error, 'FAILED_PRECONDITION');
  assert.deepEqual(h.call('reopen_period', { org: 'acme', period: '2026-01' }), { ok: true, reopened: '2026-01', closed_through: '2025-12' });
  assert.equal(h.call('status', { org: 'acme' }).closed_through, '2025-12');
  assert.equal(h.call('reopen_period', { org: 'acme', period: 2026 }).error, 'INVALID_ARGUMENT');
});

test('reopen_period: January 2000 goes back to 1999-12', () => {
  const h = createHarness();
  h.call('close_period', { org: 'o', period: '2000-01' });
  assert.deepEqual(h.call('reopen_period', { org: 'o', period: '2000-01' }), { ok: true, reopened: '2000-01', closed_through: '1999-12' });
  assert.equal(h.call('close_period', { org: 'o', period: '2000-01' }).previously_closed_through, '1999-12');
});
