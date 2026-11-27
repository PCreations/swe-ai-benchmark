import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createAuditHarness, EVENT1, EVENT2, seedFourEvents } from '../support/audit-harness.mjs';

test('persistence: restarted module answers exactly as the original', () => {
  const h = seedFourEvents(createAuditHarness());
  h.call('set_retention', { org: 'acme', days: 30 });
  h.call('place_hold', { org: 'acme', hold_id: 'H1', target_type: 'invoice', target_id: 'F-12' });
  h.call('purge', { org: 'acme' }, '2026-02-15T00:00:00Z');
  const again = h.restart();
  const probes = [
    ['stats', { org: 'acme' }], ['query', { org: 'acme' }], ['verify', { org: 'acme' }],
    ['export', { org: 'acme', format: 'csv' }], ['count', { org: 'acme', group_by: 'actor' }],
    ['get', { org: 'acme', seq: 1 }],
  ];
  for (const [verb, args] of probes) {
    assert.deepEqual(again.call(verb, args), h.call(verb, args), verb);
  }
  assert.deepEqual(again.call('append', EVENT2, '2026-02-16T00:00:00Z'), h.call('append', EVENT2, '2026-02-16T00:00:00Z'));
  assert.equal(again.call('append', EVENT1, '2026-01-11T09:59:59Z').error, 'FAILED_PRECONDITION');
  assert.deepEqual(again.call('append', EVENT1, '2026-02-16T00:00:00Z'), h.call('append', EVENT1, '2026-02-16T00:00:00Z'));
});

test('persistence: idempotency index survives a restart', () => {
  const h = seedFourEvents(createAuditHarness());
  const again = h.restart();
  assert.equal(again.call('append', EVENT2).duplicate, true);
  assert.equal(again.call('append', { ...EVENT2, actor: 'bob' }).error, 'CONFLICT');
});

test('views are detached from the stored chain', () => {
  const h = seedFourEvents(createAuditHarness());
  h.call('get', { org: 'acme', seq: 2 }).event.data.total = 0;
  h.module.snapshot().organizations[0].events[1].data.total = 0;
  assert.equal(h.call('verify', { org: 'acme' }).valid, true);
});

test('module contract: thirteen handlers, empty api, reads never mark dirty', () => {
  const h = createAuditHarness();
  assert.equal(h.module.id, 'audit');
  assert.equal(Object.keys(h.module.handlers).length, 13);
  assert.deepEqual(h.module.api, {});
  h.call('stats', { org: 'acme' });
  h.call('query', { org: 'acme' });
  h.call('purge', { org: 'acme' });
  assert.equal(h.counters.dirty, 0);
  assert.deepEqual(h.module.snapshot().organizations, []);
});
