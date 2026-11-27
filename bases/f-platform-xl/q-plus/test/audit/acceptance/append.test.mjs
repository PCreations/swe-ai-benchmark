import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createAuditHarness, EVENT1, EVENT2, HASH1, HASH2, ZERO } from '../support/audit-harness.mjs';

test('append: documented example 1 on an empty organisation', () => {
  const h = createAuditHarness();
  assert.deepEqual(h.call('append', EVENT1, '2026-01-10T08:00:00Z'), {
    ok: true, duplicate: false,
    event: {
      seq: 1, at: '2026-01-10T08:00:00Z', actor: 'alice', action: 'user.login', severity: 'info',
      target_type: 'user', target_id: 'u-1', event_id: null, data: {}, prev_hash: ZERO, hash: HASH1,
    },
  });
  assert.equal(h.counters.dirty, 1);
});

test('append: documented example 2, data sorted and hashed canonically', () => {
  const h = createAuditHarness();
  h.call('append', EVENT1, '2026-01-10T08:00:00Z');
  const r = h.call('append', EVENT2, '2026-01-10T08:05:00Z');
  assert.deepEqual(Object.keys(r.event.data), ['note', 'paid', 'ref', 'total']);
  assert.deepEqual(r.event, {
    seq: 2, at: '2026-01-10T08:05:00Z', actor: 'alice', action: 'invoice.update', severity: 'warning',
    target_type: 'invoice', target_id: 'F-12', event_id: 'ev-1',
    data: { note: 'ligne\t"1"', paid: false, ref: null, total: 120050 }, prev_hash: HASH1, hash: HASH2,
  });
});

test('append: idempotent replay, CONFLICT on other content, FAILED_PRECONDITION on clock regression', () => {
  const h = createAuditHarness();
  h.call('append', EVENT1, '2026-01-10T08:00:00Z');
  const first = h.call('append', EVENT2, '2026-01-10T08:05:00Z');
  const replay = h.call('append', { ...EVENT2, data: { ref: null, paid: false, note: 'ligne\t"1"', total: 120050 } }, '2026-01-12T00:00:00Z');
  assert.deepEqual(replay, { ...first, duplicate: true });
  assert.equal(h.call('append', { ...EVENT2, actor: 'bob' }).error, 'CONFLICT');
  assert.equal(h.call('append', { ...EVENT2, data: { ...EVENT2.data, total: '120050' } }).error, 'CONFLICT');
  assert.equal(h.call('append', EVENT1, '2026-01-10T08:04:00Z').error, 'FAILED_PRECONDITION');
  assert.equal(h.call('append', { ...EVENT2 }, '2026-01-01T00:00:00Z').duplicate, true);
  assert.equal(h.call('append', EVENT1, '2026-01-10T08:05:00Z').event.seq, 3);
});

test('append: replay with the explicit default severity is a duplicate', () => {
  const h = createAuditHarness();
  h.call('append', { ...EVENT1, event_id: 'k' });
  assert.equal(h.call('append', { ...EVENT1, event_id: 'k', severity: 'info', data: {} }).duplicate, true);
  assert.equal(h.call('append', { ...EVENT1, event_id: 'k', severity: 'notice' }).error, 'CONFLICT');
});

test('append: INVALID_ARGUMENT for malformed fields and payloads', () => {
  const h = createAuditHarness();
  const many = Object.fromEntries(Array.from({ length: 21 }, (_, i) => [`k${i}`, i]));
  const variants = [
    null, [], { ...EVENT1, org: undefined }, { ...EVENT1, extra: 1 },
    { ...EVENT1, actor: '.alice' }, { ...EVENT1, actor: 'a'.repeat(65) },
    { ...EVENT1, action: 'User.login' }, { ...EVENT1, action: 'a.b.c.d.e' }, { ...EVENT1, action: 'a.' },
    { ...EVENT1, action: `a${'b'.repeat(64)}` },
    { ...EVENT1, target_type: '9x' }, { ...EVENT1, target_id: 'x y' }, { ...EVENT1, severity: 'error' },
    { ...EVENT1, event_id: null }, { ...EVENT1, event_id: 'a.b' }, { ...EVENT1, data: null },
    { ...EVENT1, data: [] }, { ...EVENT1, data: { a: { b: 1 } } }, { ...EVENT1, data: { a: [1] } },
    { ...EVENT1, data: { a: 1.5 } }, { ...EVENT1, data: { a: 2 ** 53 } }, { ...EVENT1, data: many },
    { ...EVENT1, data: { A: 1 } }, { ...EVENT1, data: { a: 'x'.repeat(201) } }, { ...EVENT1, data: { a: '\ud800' } },
  ];
  for (const args of variants) {
    assert.equal(h.call('append', args).error, 'INVALID_ARGUMENT', JSON.stringify(args));
  }
  assert.equal(h.counters.dirty, 0);
});

test('append: data strings are NFC-normalised, keep controls, -0 becomes 0', () => {
  const h = createAuditHarness();
  const r = h.call('append', { ...EVENT1, data: { s: 'é\u0000 ', z: -0, big: -(2 ** 53 - 1), long: '😀'.repeat(200) } });
  assert.equal(r.event.data.s, 'é\u0000 ');
  assert.ok(Object.is(r.event.data.z, 0));
  assert.equal(r.event.data.big, -(2 ** 53 - 1));
  assert.equal(h.call('append', { ...EVENT1, action: `a${'b'.repeat(63)}` }).ok, true);
  assert.equal(h.call('verify', { org: 'acme' }).valid, true);
});

test('append: RESOURCE_EXHAUSTED at 10 000 retained events', () => {
  const h = createAuditHarness();
  const batch = Array.from({ length: 50 }, () => ({ actor: 'a', action: 'x', target_type: 't', target_id: '1' }));
  for (let i = 0; i < 200; i += 1) {
    assert.equal(h.call('append_batch', { org: 'big', events: batch }).ok, true);
  }
  assert.equal(h.call('append', { ...EVENT1, org: 'big' }).error, 'RESOURCE_EXHAUSTED');
  assert.equal(h.call('stats', { org: 'big' }).count, 10000);
});
