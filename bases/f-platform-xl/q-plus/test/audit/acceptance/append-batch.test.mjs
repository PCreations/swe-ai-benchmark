import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createAuditHarness, EVENT1, EVENT2, seedFourEvents } from '../support/audit-harness.mjs';

const strip = ({ org, ...rest }) => rest;

test('append_batch: new items and duplicates in list order, same at', () => {
  const h = seedFourEvents(createAuditHarness());
  const r = h.call('append_batch', { org: 'acme', events: [strip(EVENT1), strip(EVENT2), { ...strip(EVENT1), event_id: 'n1' }] }, '2026-01-12T00:00:00Z');
  assert.equal(r.ok, true);
  assert.equal(r.appended, 2);
  assert.equal(r.duplicates, 1);
  assert.deepEqual(r.events.map((e) => e.seq), [5, 2, 6]);
  assert.deepEqual(r.events.map((e) => e.at), ['2026-01-12T00:00:00Z', '2026-01-10T08:05:00Z', '2026-01-12T00:00:00Z']);
  assert.equal(r.events[2].prev_hash, r.events[0].hash);
});

test('append_batch: all duplicates succeed even with a past clock', () => {
  const h = seedFourEvents(createAuditHarness());
  const r = h.call('append_batch', { org: 'acme', events: [strip(EVENT2)] }, '2025-01-01T00:00:00Z');
  assert.deepEqual([r.appended, r.duplicates, r.events[0].seq], [0, 1, 2]);
});

test('append_batch: INVALID_ARGUMENT for shape and shared event ids', () => {
  const h = createAuditHarness();
  assert.equal(h.call('append_batch', { org: 'acme', events: [] }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('append_batch', { org: 'acme', events: [EVENT1] }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('append_batch', { org: 'acme', events: Array(51).fill(strip(EVENT1)) }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('append_batch', { org: 'acme', events: [{ ...strip(EVENT1), event_id: 'x' }, { ...strip(EVENT1), event_id: 'x' }] }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('append_batch', { org: 'acme', events: 'x' }).error, 'INVALID_ARGUMENT');
});

test('append_batch: CONFLICT makes the whole batch fail', () => {
  const h = seedFourEvents(createAuditHarness());
  const r = h.call('append_batch', { org: 'acme', events: [strip(EVENT1), { ...strip(EVENT2), actor: 'bob' }] });
  assert.equal(r.error, 'CONFLICT');
  assert.equal(h.call('stats', { org: 'acme' }).last_seq, 4);
});

test('append_batch: FAILED_PRECONDITION and RESOURCE_EXHAUSTED', () => {
  const h = seedFourEvents(createAuditHarness());
  assert.equal(h.call('append_batch', { org: 'acme', events: [strip(EVENT2), strip(EVENT1)] }, '2026-01-01T00:00:00Z').error, 'FAILED_PRECONDITION');
  const big = createAuditHarness();
  const batch = Array.from({ length: 50 }, () => strip(EVENT1));
  for (let i = 0; i < 199; i += 1) big.call('append_batch', { org: 'acme', events: batch });
  big.call('append_batch', { org: 'acme', events: batch.slice(0, 49) });
  assert.equal(big.call('append_batch', { org: 'acme', events: batch.slice(0, 2) }).error, 'RESOURCE_EXHAUSTED');
  assert.equal(big.call('append_batch', { org: 'acme', events: batch.slice(0, 1) }).appended, 1);
});
