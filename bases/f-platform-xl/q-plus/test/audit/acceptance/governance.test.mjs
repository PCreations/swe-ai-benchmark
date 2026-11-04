import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createAuditHarness, EVENT1, EVENT2, HASH1, ZERO, seedFourEvents } from '../support/audit-harness.mjs';

function heldScenario() {
  const h = seedFourEvents(createAuditHarness());
  h.call('set_retention', { org: 'acme', days: 30 });
  h.call('place_hold', { org: 'acme', hold_id: 'H1', target_type: 'invoice', target_id: 'F-12' }, '2026-02-01T00:00:00Z');
  return h;
}

test('set_retention: sets, reports previous, accepts null', () => {
  const h = createAuditHarness();
  assert.deepEqual(h.call('set_retention', { org: 'acme', days: 30 }), { ok: true, retention_days: 30, previous: null });
  assert.deepEqual(h.call('set_retention', { org: 'acme', days: null }), { ok: true, retention_days: null, previous: 30 });
  for (const days of [0, 3651, 1.5, '30']) {
    assert.equal(h.call('set_retention', { org: 'acme', days }).error, 'INVALID_ARGUMENT');
  }
  assert.equal(h.call('set_retention', { org: 'acme' }).error, 'INVALID_ARGUMENT');
});

test('purge: documented example stopped by a hold, then resumed after release', () => {
  const h = heldScenario();
  assert.deepEqual(h.call('purge', { org: 'acme' }, '2026-02-15T00:00:00Z'), {
    ok: true, cutoff: '2026-01-16T00:00:00Z', purged: 1, purged_through: 1, anchor_hash: HASH1, stopped_by_hold: 2, remaining: 3,
  });
  const event4 = h.call('get', { org: 'acme', seq: 4 }).event;
  assert.deepEqual(h.call('release_hold', { org: 'acme', hold_id: 'H1' }), { ok: true, hold_id: 'H1', released: true, remaining_holds: 0 });
  const r = h.call('purge', { org: 'acme' }, '2026-02-15T00:00:03Z');
  assert.deepEqual(r, { ok: true, cutoff: '2026-01-16T00:00:03Z', purged: 3, purged_through: 4, anchor_hash: event4.hash, stopped_by_hold: null, remaining: 0 });
  const next = h.call('append', EVENT1, '2026-02-15T00:00:04Z');
  assert.deepEqual([next.event.seq, next.event.prev_hash], [5, event4.hash]);
  assert.equal(h.call('verify', { org: 'acme' }).valid, true);
});

test('purge: purged event ids can be reused and produce new events', () => {
  const h = heldScenario();
  h.call('release_hold', { org: 'acme', hold_id: 'H1' });
  h.call('purge', { org: 'acme' }, '2026-03-01T00:00:00Z');
  const again = h.call('append', { ...EVENT2, actor: 'bob' }, '2026-03-01T00:00:00Z');
  assert.deepEqual([again.duplicate, again.event.seq], [false, 5]);
});

test('purge: nothing to purge, recent frozen events, and a whole-type hold', () => {
  const h = heldScenario();
  assert.deepEqual(h.call('purge', { org: 'acme' }, '2026-01-20T00:00:00Z'),
    { ok: true, cutoff: '2025-12-21T00:00:00Z', purged: 0, purged_through: 0, anchor_hash: ZERO, stopped_by_hold: null, remaining: 4 });
  h.call('place_hold', { org: 'acme', hold_id: 'H0', target_type: 'user' });
  assert.equal(h.call('purge', { org: 'acme' }, '2026-03-01T00:00:00Z').stopped_by_hold, 1);
  h.call('set_retention', { org: 'acme', days: 3650 });
  assert.equal(h.call('purge', { org: 'acme' }, '2026-03-01T00:00:00Z').cutoff, '2016-03-03T00:00:00Z');
});

test('purge: INVALID_ARGUMENT and FAILED_PRECONDITION', () => {
  const h = seedFourEvents(createAuditHarness());
  assert.equal(h.call('purge', { org: 'acme', days: 1 }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('purge', { org: 'acme' }).error, 'FAILED_PRECONDITION');
  h.call('set_retention', { org: 'acme', days: 1 });
  h.call('set_retention', { org: 'acme', days: null });
  assert.equal(h.call('purge', { org: 'acme' }).error, 'FAILED_PRECONDITION');
});

test('place_hold: view, matching count and reason normalisation', () => {
  const h = seedFourEvents(createAuditHarness());
  assert.deepEqual(h.call('place_hold', { org: 'acme', hold_id: 'H1', target_type: 'user', reason: '  Litige n°4\t\n' }, '2026-02-01T00:00:00Z'), {
    ok: true, hold: { hold_id: 'H1', target_type: 'user', target_id: null, reason: 'Litige n°4', placed_at: '2026-02-01T00:00:00Z' }, matching: 3,
  });
  assert.equal(h.call('place_hold', { org: 'acme', hold_id: 'H2', target_type: 'user', target_id: 'u-1' }).matching, 2);
  assert.equal(h.call('place_hold', { org: 'acme', hold_id: 'H3', target_type: 'nothing' }).matching, 0);
});

test('place_hold: INVALID_ARGUMENT, ALREADY_EXISTS, RESOURCE_EXHAUSTED', () => {
  const h = createAuditHarness();
  const bad = [
    { hold_id: 'a b', target_type: 't' }, { hold_id: 'h', target_type: 'T' }, { hold_id: 'h', target_type: 't', target_id: null },
    { hold_id: 'h', target_type: 't', reason: 'a\u0007' }, { hold_id: 'h', target_type: 't', reason: 'x'.repeat(141) },
    { hold_id: 'h', target_type: 't', reason: '\udfff' }, { hold_id: 'h' },
  ];
  for (const args of bad) {
    assert.equal(h.call('place_hold', { org: 'acme', ...args }).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
  h.call('place_hold', { org: 'acme', hold_id: 'h0', target_type: 't' });
  assert.equal(h.call('place_hold', { org: 'acme', hold_id: 'h0', target_type: 'u' }).error, 'ALREADY_EXISTS');
  for (let i = 1; i < 20; i += 1) h.call('place_hold', { org: 'acme', hold_id: `h${i}`, target_type: 't' });
  assert.equal(h.call('place_hold', { org: 'acme', hold_id: 'h20', target_type: 't' }).error, 'RESOURCE_EXHAUSTED');
  assert.equal(h.call('place_hold', { org: 'acme', hold_id: 'h0', target_type: 't' }).error, 'ALREADY_EXISTS');
});

test('release_hold: INVALID_ARGUMENT and NOT_FOUND; the id becomes free', () => {
  const h = createAuditHarness();
  assert.equal(h.call('release_hold', { org: 'acme' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('release_hold', { org: 'acme', hold_id: 'H1' }).error, 'NOT_FOUND');
  h.call('place_hold', { org: 'acme', hold_id: 'H1', target_type: 't' });
  h.call('place_hold', { org: 'acme', hold_id: 'H2', target_type: 't' });
  assert.equal(h.call('release_hold', { org: 'acme', hold_id: 'H1' }).remaining_holds, 1);
  assert.equal(h.call('place_hold', { org: 'acme', hold_id: 'H1', target_type: 't' }).ok, true);
});

test('stats: empty organisation and full summary with sorted holds', () => {
  const h = createAuditHarness();
  assert.deepEqual(h.call('stats', { org: 'nobody' }), {
    ok: true, org: 'nobody', count: 0, first_seq: null, last_seq: 0, head_hash: ZERO, purged_through: 0,
    anchor_hash: ZERO, retention_days: null, last_at: null, holds: [],
  });
  const s = heldScenario();
  s.call('place_hold', { org: 'acme', hold_id: 'A0', target_type: 'nothing' }, '2026-02-02T00:00:00Z');
  s.call('purge', { org: 'acme' }, '2026-02-15T00:00:00Z');
  const r = s.call('stats', { org: 'acme' });
  assert.deepEqual([r.count, r.first_seq, r.last_seq, r.purged_through, r.retention_days, r.last_at],
    [3, 2, 4, 1, 30, '2026-01-11T10:00:00Z']);
  assert.deepEqual(r.holds.map((x) => x.hold_id), ['A0', 'H1']);
  assert.equal(s.call('stats', { org: 'ACME' }).error, 'INVALID_ARGUMENT');
});
