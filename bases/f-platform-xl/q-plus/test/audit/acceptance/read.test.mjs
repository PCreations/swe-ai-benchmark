import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createAuditHarness, HASH1, seedFourEvents } from '../support/audit-harness.mjs';

const seqs = (r) => r.events.map((e) => e.seq);

test('get: returns a retained event', () => {
  const h = seedFourEvents(createAuditHarness());
  const r = h.call('get', { org: 'acme', seq: 1 });
  assert.equal(r.event.hash, HASH1);
  assert.equal(h.counters.dirty, 4);
});

test('get: INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION', () => {
  const h = seedFourEvents(createAuditHarness());
  for (const seq of [0, 1.5, '1', 1000000001]) {
    assert.equal(h.call('get', { org: 'acme', seq }).error, 'INVALID_ARGUMENT');
  }
  assert.equal(h.call('get', { org: 'acme', seq: 5 }).error, 'NOT_FOUND');
  assert.equal(h.call('get', { org: 'nobody', seq: 1 }).error, 'NOT_FOUND');
  h.call('set_retention', { org: 'acme', days: 1 });
  h.call('purge', { org: 'acme' }, '2026-01-11T09:30:00Z');
  assert.equal(h.call('get', { org: 'acme', seq: 2 }).error, 'FAILED_PRECONDITION');
  assert.equal(h.call('get', { org: 'acme', seq: 3 }).event.seq, 3);
});

test('query: documented pagination examples', () => {
  const h = seedFourEvents(createAuditHarness());
  const first = h.call('query', { org: 'acme', limit: 2 });
  assert.deepEqual([seqs(first), first.next_cursor], [[4, 3], 'desc:3']);
  const second = h.call('query', { org: 'acme', limit: 2, cursor: 'desc:3' });
  assert.deepEqual([seqs(second), second.next_cursor], [[2, 1], null]);
  assert.equal(h.call('query', { org: 'acme', limit: 2, cursor: 'asc:3' }).error, 'INVALID_ARGUMENT');
  assert.deepEqual(seqs(h.call('query', { org: 'acme', action_prefix: 'user', order: 'asc' })), [1, 3]);
});

test('query: ascending pages and cursors on missing seqs', () => {
  const h = seedFourEvents(createAuditHarness());
  const page = h.call('query', { org: 'acme', order: 'asc', limit: 3 });
  assert.deepEqual([seqs(page), page.next_cursor], [[1, 2, 3], 'asc:3']);
  assert.deepEqual(seqs(h.call('query', { org: 'acme', order: 'asc', cursor: 'asc:0' })), [1, 2, 3, 4]);
  assert.deepEqual(seqs(h.call('query', { org: 'acme', cursor: 'desc:99' })), [4, 3, 2, 1]);
  assert.deepEqual(h.call('query', { org: 'acme', order: 'asc', cursor: 'asc:4' }), { ok: true, events: [], next_cursor: null });
});

test('query: filters combine with AND', () => {
  const h = seedFourEvents(createAuditHarness());
  const q = (args) => seqs(h.call('query', { org: 'acme', order: 'asc', ...args }));
  assert.deepEqual(q({ actor: 'alice' }), [1, 2]);
  assert.deepEqual(q({ action_prefix: 'invoice' }), [2]);
  assert.deepEqual(q({ action_prefix: 'invoice.update' }), [2]);
  assert.deepEqual(q({ target_type: 'user', target_id: 'u-1' }), [1, 4]);
  assert.deepEqual(q({ severity_min: 'notice' }), [2, 3, 4]);
  assert.deepEqual(q({ severity_min: 'critical' }), [4]);
  assert.deepEqual(q({ from: '2026-01-10T08:05:00Z', to: '2026-01-11T10:00:00Z' }), [2, 3]);
  assert.deepEqual(q({ from: '2026-01-11T09:00:00Z', to: '2026-01-11T09:00:00Z' }), []);
  assert.deepEqual(q({ actor: 'alice', severity_min: 'warning' }), [2]);
});

test('query: INVALID_ARGUMENT and OUT_OF_RANGE', () => {
  const h = seedFourEvents(createAuditHarness());
  const bad = [
    { target_id: 'u-1' }, { cursor: 'desc:03' }, { cursor: 'up:3' }, { cursor: 'desc:12345678901' },
    { order: 'desc', cursor: 'asc:1' }, { limit: 0 }, { limit: 101 }, { from: '2026-02-30T00:00:00Z' },
    { to: '2026-01-10T24:00:00Z' }, { severity_min: 'debug' }, { action_prefix: 'a..b' }, { order: null },
  ];
  for (const args of bad) {
    assert.equal(h.call('query', { org: 'acme', ...args }).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
  assert.equal(h.call('query', { org: 'acme', from: '2026-01-11T00:00:01Z', to: '2026-01-11T00:00:00Z' }).error, 'OUT_OF_RANGE');
});

test('count: documented example with ties broken by key', () => {
  const h = seedFourEvents(createAuditHarness());
  assert.deepEqual(h.call('count', { org: 'acme', group_by: 'day', top: 1 }),
    { ok: true, group_by: 'day', total: 4, groups: [{ key: '2026-01-10', count: 2 }], other: 2 });
});

test('count: other groupings and filters', () => {
  const h = seedFourEvents(createAuditHarness());
  assert.deepEqual(h.call('count', { org: 'acme', group_by: 'actor' }).groups,
    [{ key: 'alice', count: 2 }, { key: 'bob', count: 1 }, { key: 'svc:batch', count: 1 }]);
  assert.deepEqual(h.call('count', { org: 'acme', group_by: 'target_type', action_prefix: 'user' }),
    { ok: true, group_by: 'target_type', total: 2, groups: [{ key: 'user', count: 2 }], other: 0 });
  assert.deepEqual(h.call('count', { org: 'acme', group_by: 'severity', top: 2 }).other, 2);
  assert.deepEqual(h.call('count', { org: 'acme', group_by: 'action' }).groups.map((g) => g.key),
    ['invoice.update', 'user', 'user.login', 'username.change']);
  assert.deepEqual(h.call('count', { org: 'nobody', group_by: 'day' }), { ok: true, group_by: 'day', total: 0, groups: [], other: 0 });
});

test('count: INVALID_ARGUMENT and OUT_OF_RANGE', () => {
  const h = createAuditHarness();
  assert.equal(h.call('count', { org: 'acme' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('count', { org: 'acme', group_by: 'hour' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('count', { org: 'acme', group_by: 'day', top: 0 }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('count', { org: 'acme', group_by: 'day', target_id: 'x' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('count', { org: 'acme', group_by: 'day', from: '2026-01-02T00:00:00Z', to: '2026-01-01T00:00:00Z' }).error, 'OUT_OF_RANGE');
});
