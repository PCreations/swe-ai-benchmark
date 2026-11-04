import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, line, seedDocScenario } from '../support/ledger-harness.mjs';

test('status: unknown organisation is empty', () => {
  const h = createHarness();
  assert.deepEqual(h.call('status', { org: 'nobody' }), {
    ok: true, org: 'nobody', closed_through: null,
    accounts: { active: 0, archived: 0 }, entries: { draft: 0, posted: 0 }, next_number: 1,
  });
  assert.equal(h.call('status', { org: 'Nobody' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('status', {}).error, 'INVALID_ARGUMENT');
  assert.deepEqual(h.module.snapshot().organizations, []);
});

test('status: counts accounts and entries', () => {
  const h = seedDocScenario(createHarness());
  h.call('update_account', { org: 'acme', code: '101', name: 'Capital social' });
  h.call('create_account', { org: 'acme', code: '108', name: 'X', type: 'equity' });
  h.call('update_account', { org: 'acme', code: '108', status: 'archived' });
  h.call('create_entry', { org: 'acme', entry_id: 'D', date: '2026-02-20', lines: [line('512', 'debit', 1), line('101', 'credit', 1)] });
  assert.deepEqual(h.call('status', { org: 'acme' }), {
    ok: true, org: 'acme', closed_through: '2026-01',
    accounts: { active: 5, archived: 1 }, entries: { draft: 1, posted: 4 }, next_number: 5,
  });
});

test('persistence: a restarted module answers exactly as the original', () => {
  const h = seedDocScenario(createHarness());
  h.call('create_entry', { org: 'acme', entry_id: 'D', date: '2026-02-20', lines: [line('512', 'debit', 1), line('101', 'credit', 2)] });
  const again = h.restart();
  const probes = [
    ['status', { org: 'acme' }],
    ['list_accounts', { org: 'acme' }],
    ['list_entries', { org: 'acme', limit: 100 }],
    ['get_entry', { org: 'acme', entry_id: 'D' }],
    ['trial_balance', { org: 'acme', from: '2026-01', to: '2026-03', include_zero: true }],
    ['export', { org: 'acme', from: '2026-01-01', to: '2026-12-31', format: 'fixed' }],
  ];
  for (const [verb, args] of probes) {
    assert.deepEqual(again.call(verb, args), h.call(verb, args), verb);
  }
  const next = { org: 'acme', entry_id: 'N', date: '2026-03-03', post: true, lines: [line('512', 'debit', 1), line('101', 'credit', 1)] };
  assert.deepEqual(again.call('create_entry', next), h.call('create_entry', next));
  assert.equal(again.call('close_period', { org: 'acme', period: '2026-01' }).error, 'CONFLICT');
});

test('persistence: snapshot is detached from the live state', () => {
  const h = seedDocScenario(createHarness());
  const snapshot = h.module.snapshot();
  snapshot.organizations[0].accounts[0].name = 'changed';
  snapshot.organizations[0].entries[0].lines[0].amount = 1;
  assert.equal(h.call('list_accounts', { org: 'acme' }).accounts[0].name, 'Capital');
  assert.equal(h.call('get_entry', { org: 'acme', entry_id: 'E1' }).entry.lines[0].amount, 1000000);
});

test('handlers: one per documented operation; reads do not mark dirty', () => {
  const h = createHarness();
  assert.equal(Object.keys(h.module.handlers).length, 16);
  assert.equal(h.module.id, 'ledger');
  h.call('status', { org: 'acme' });
  h.call('list_entries', { org: 'acme' });
  assert.equal(h.counters.dirty, 0);
});
