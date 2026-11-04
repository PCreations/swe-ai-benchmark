import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createAuditHarness, HASH1, ZERO, seedFourEvents } from '../support/audit-harness.mjs';

function tampered(mutate) {
  const h = seedFourEvents(createAuditHarness());
  const state = JSON.parse(JSON.stringify(h.module.snapshot()));
  mutate(state.organizations[0]);
  return createAuditHarness(state);
}

test('verify: a log kept by the module is valid', () => {
  const h = seedFourEvents(createAuditHarness());
  const r = h.call('verify', { org: 'acme' });
  assert.deepEqual(r, {
    ok: true, valid: true, checked: 4, first_seq: 1, last_seq: 4,
    head_hash: h.call('stats', { org: 'acme' }).head_hash, failure: null,
  });
  assert.deepEqual(h.call('verify', { org: 'nobody' }),
    { ok: true, valid: true, checked: 0, first_seq: null, last_seq: null, head_hash: ZERO, failure: null });
});

test('verify: range only checks the interval', () => {
  const h = seedFourEvents(createAuditHarness());
  const r = h.call('verify', { org: 'acme', from_seq: 2, to_seq: 3 });
  assert.deepEqual([r.checked, r.first_seq, r.last_seq], [2, 2, 3]);
  const t = tampered((org) => { org.events[0].actor = 'mallory'; });
  assert.equal(t.call('verify', { org: 'acme', from_seq: 2 }).valid, true);
});

test('verify: detects hash_mismatch, prev_hash_mismatch and seq_gap', () => {
  const hashBroken = tampered((org) => { org.events[1].data.total = 1; });
  assert.deepEqual(hashBroken.call('verify', { org: 'acme' }),
    { ok: true, valid: false, checked: 1, first_seq: 1, last_seq: 1, head_hash: hashBroken.call('stats', { org: 'acme' }).head_hash, failure: { seq: 2, reason: 'hash_mismatch' } });
  const linkBroken = tampered((org) => { org.events[2].prev_hash = HASH1; });
  assert.deepEqual(linkBroken.call('verify', { org: 'acme' }).failure, { seq: 3, reason: 'prev_hash_mismatch' });
  const gap = tampered((org) => { org.events.splice(1, 1); });
  assert.deepEqual(gap.call('verify', { org: 'acme' }).failure, { seq: 3, reason: 'seq_gap' });
});

test('verify: after a purge the anchor links the chain', () => {
  const h = seedFourEvents(createAuditHarness());
  h.call('set_retention', { org: 'acme', days: 1 });
  h.call('purge', { org: 'acme' }, '2026-01-11T09:30:00Z');
  assert.deepEqual(h.call('verify', { org: 'acme' }).checked, 2);
});

test('verify: INVALID_ARGUMENT and OUT_OF_RANGE', () => {
  const h = createAuditHarness();
  assert.equal(h.call('verify', { org: 'acme', from_seq: null }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('verify', { org: 'acme', from_seq: 5, to_seq: 4 }).error, 'OUT_OF_RANGE');
});

test('verify_chain: documented example with a zeroed hash', () => {
  const h = seedFourEvents(createAuditHarness());
  const record = { ...h.call('get', { org: 'acme', seq: 1 }).event, hash: ZERO };
  assert.deepEqual(h.call('verify_chain', { org: 'acme', records: [record] }),
    { ok: true, valid: false, checked: 0, head_hash: null, failure: { index: 0, seq: 1, reason: 'hash_mismatch' } });
});

test('verify_chain: a re-read export is valid, and org enters the digest', () => {
  const h = seedFourEvents(createAuditHarness());
  const records = h.call('export', { org: 'acme', format: 'jsonl' }).content.trim().split('\n').map((l) => JSON.parse(l));
  const r = h.call('verify_chain', { org: 'acme', records, expected_prev_hash: ZERO });
  assert.deepEqual(r, { ok: true, valid: true, checked: 4, head_hash: records[3].hash, failure: null });
  assert.equal(h.call('verify_chain', { org: 'other', records }).failure.reason, 'hash_mismatch');
  assert.equal(h.counters.dirty, 4);
});

test('verify_chain: seq_gap, time_regression, prev_hash_mismatch', () => {
  const h = seedFourEvents(createAuditHarness());
  const records = h.call('query', { org: 'acme', order: 'asc' }).events;
  assert.deepEqual(h.call('verify_chain', { org: 'acme', records: [records[0], records[2]] }).failure, { index: 1, seq: 3, reason: 'seq_gap' });
  const early = { ...records[1], at: '2026-01-01T00:00:00Z' };
  assert.deepEqual(h.call('verify_chain', { org: 'acme', records: [records[0], early] }).failure, { index: 1, seq: 2, reason: 'time_regression' });
  assert.deepEqual(h.call('verify_chain', { org: 'acme', records: [records[1]], expected_prev_hash: ZERO }).failure, { index: 0, seq: 2, reason: 'prev_hash_mismatch' });
  const swapped = { ...records[2], prev_hash: records[0].hash };
  assert.deepEqual(h.call('verify_chain', { org: 'acme', records: [records[1], swapped] }).failure, { index: 1, seq: 3, reason: 'prev_hash_mismatch' });
  assert.equal(h.call('verify_chain', { org: 'acme', records: [records[3]] }).valid, true);
});

test('verify_chain: data is hashed as received, without NFC', () => {
  const h = createAuditHarness();
  const event = h.call('append', { org: 'acme', actor: 'a', action: 'x', target_type: 't', target_id: '1', data: { s: 'é' } }).event;
  assert.equal(h.call('verify_chain', { org: 'acme', records: [event] }).valid, true);
  const decomposed = { ...event, data: { s: 'é' } };
  assert.equal(h.call('verify_chain', { org: 'acme', records: [decomposed] }).failure.reason, 'hash_mismatch');
});

test('verify_chain: INVALID_ARGUMENT for malformed records', () => {
  const h = seedFourEvents(createAuditHarness());
  const record = h.call('get', { org: 'acme', seq: 1 }).event;
  const { hash, ...missing } = record;
  const bad = [
    { records: [] }, { records: [missing] }, { records: [{ ...record, org: 'acme' }] },
    { records: [{ ...record, hash: 'ABC' }] }, { records: [{ ...record, event_id: 5 }] },
    { records: [{ ...record, data: { a: 1.5 } }] }, { records: [record], expected_prev_hash: null },
    { records: Array(201).fill(record) },
  ];
  for (const args of bad) {
    assert.equal(h.call('verify_chain', { org: 'acme', ...args }).error, 'INVALID_ARGUMENT');
  }
  assert.equal(hash.length, 64);
});
