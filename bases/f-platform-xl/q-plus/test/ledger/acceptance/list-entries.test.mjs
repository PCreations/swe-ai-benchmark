import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, line, seedDocScenario } from '../support/ledger-harness.mjs';

function scenario() {
  const h = seedDocScenario(createHarness());
  h.call('create_entry', { org: 'acme', entry_id: 'D1', date: '2026-02-10', lines: [line('606', 'debit', 1), line('512', 'credit', 1)] });
  return h;
}

test('list_entries: sorted by date then entry id, drafts mixed in', () => {
  const h = scenario();
  const r = h.call('list_entries', { org: 'acme' });
  assert.deepEqual(r.entries.map((e) => e.entry_id), ['E1', 'D1', 'E2', 'E3', 'R2']);
  assert.equal(r.next_cursor, null);
  assert.deepEqual(r.entries[2], {
    entry_id: 'E2', status: 'posted', number: 2, date: '2026-02-10', memo: 'Facture "F-12"',
    debit_total: 120050, credit_total: 120050, line_count: 2, reverses: null, reversed_by: 'R2',
  });
});

test('list_entries: filters combine', () => {
  const h = scenario();
  const ids = (args) => h.call('list_entries', { org: 'acme', ...args }).entries.map((e) => e.entry_id);
  assert.deepEqual(ids({ status: 'draft' }), ['D1']);
  assert.deepEqual(ids({ status: 'posted', from: '2026-02-10', to: '2026-02-15' }), ['E2', 'E3']);
  assert.deepEqual(ids({ account: '512' }), ['E1', 'D1', 'E2', 'R2']);
  assert.deepEqual(ids({ account: '9999' }), []);
  assert.deepEqual(ids({ from: '2026-03-01' }), ['R2']);
  assert.deepEqual(ids({ to: '2026-01-31' }), ['E1']);
});

test('list_entries: pagination with cursors, the key need not exist', () => {
  const h = scenario();
  const first = h.call('list_entries', { org: 'acme', limit: 2 });
  assert.deepEqual(first.entries.map((e) => e.entry_id), ['E1', 'D1']);
  assert.equal(first.next_cursor, '2026-02-10~D1');
  const second = h.call('list_entries', { org: 'acme', limit: 2, cursor: first.next_cursor });
  assert.deepEqual(second.entries.map((e) => e.entry_id), ['E2', 'E3']);
  assert.equal(second.next_cursor, '2026-02-15~E3');
  const last = h.call('list_entries', { org: 'acme', limit: 2, cursor: second.next_cursor });
  assert.deepEqual(last.entries.map((e) => e.entry_id), ['R2']);
  assert.equal(last.next_cursor, null);
  const ghost = h.call('list_entries', { org: 'acme', cursor: '2026-02-10~E1' });
  assert.deepEqual(ghost.entries.map((e) => e.entry_id), ['E2', 'E3', 'R2']);
  assert.deepEqual(h.call('list_entries', { org: 'acme', cursor: '2099-12-31~Z' }), { ok: true, entries: [], next_cursor: null });
});

test('list_entries: INVALID_ARGUMENT for malformed cursor and limits', () => {
  const h = scenario();
  for (const cursor of ['2026-02-10', '2026-02-30~E1', '2026-02-10~E 1', '2026-02-10~E1~x', 5]) {
    assert.equal(h.call('list_entries', { org: 'acme', cursor }).error, 'INVALID_ARGUMENT');
  }
  for (const limit of [0, 101, 2.5, '5']) {
    assert.equal(h.call('list_entries', { org: 'acme', limit }).error, 'INVALID_ARGUMENT');
  }
  assert.equal(h.call('list_entries', { org: 'acme', status: 'all' }).error, 'INVALID_ARGUMENT');
});

test('list_entries: OUT_OF_RANGE when from > to', () => {
  const h = scenario();
  assert.equal(h.call('list_entries', { org: 'acme', from: '2026-02-02', to: '2026-02-01' }).error, 'OUT_OF_RANGE');
  assert.equal(h.call('list_entries', { org: 'acme', from: '2026-02-01', to: '2026-02-01' }).ok, true);
});
