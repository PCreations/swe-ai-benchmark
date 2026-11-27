import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createAuditHarness, HASH1, HASH2, seedFourEvents } from '../support/audit-harness.mjs';

test('export csv: documented line of event 2 and header', () => {
  const h = seedFourEvents(createAuditHarness());
  const r = h.call('export', { org: 'acme', format: 'csv', from_seq: 1, to_seq: 2 });
  assert.equal(r.content, [
    'seq,at,actor,action,severity,target_type,target_id,event_id,data,prev_hash,hash',
    `1,2026-01-10T08:00:00Z,alice,user.login,info,user,u-1,,{},${'0'.repeat(64)},${HASH1}`,
    `2,2026-01-10T08:05:00Z,alice,invoice.update,warning,invoice,F-12,ev-1,"{""note"":""ligne\\t\\""1\\"""",""paid"":false,""ref"":null,""total"":120050}",${HASH1},${HASH2}`,
  ].map((row) => `${row}\r\n`).join(''));
  assert.deepEqual([r.format, r.count, r.first_seq, r.last_seq], ['csv', 2, 1, 2]);
});

test('export jsonl: canonical views, one per line', () => {
  const h = seedFourEvents(createAuditHarness());
  const r = h.call('export', { org: 'acme', format: 'jsonl' });
  const lines = r.content.split('\n');
  assert.equal(lines.length, 5);
  assert.equal(lines[4], '');
  assert.equal(lines[0], `{"action":"user.login","actor":"alice","at":"2026-01-10T08:00:00Z","data":{},"event_id":null,"hash":"${HASH1}","prev_hash":"${'0'.repeat(64)}","seq":1,"severity":"info","target_id":"u-1","target_type":"user"}`);
  assert.equal(JSON.parse(lines[1]).data.note, 'ligne\t"1"');
  assert.equal(r.count, 4);
});

test('export: empty selections and purged seqs', () => {
  const h = seedFourEvents(createAuditHarness());
  assert.deepEqual(h.call('export', { org: 'acme', format: 'jsonl', from_seq: 9 }),
    { ok: true, format: 'jsonl', count: 0, first_seq: null, last_seq: null, content: '' });
  assert.equal(h.call('export', { org: 'nobody', format: 'csv' }).content, 'seq,at,actor,action,severity,target_type,target_id,event_id,data,prev_hash,hash\r\n');
  h.call('set_retention', { org: 'acme', days: 1 });
  h.call('purge', { org: 'acme' }, '2026-01-11T09:30:00Z');
  const r = h.call('export', { org: 'acme', format: 'jsonl', to_seq: 3 });
  assert.deepEqual([r.count, r.first_seq, r.last_seq], [1, 3, 3]);
});

test('export: INVALID_ARGUMENT, OUT_OF_RANGE, RESOURCE_EXHAUSTED', () => {
  const h = createAuditHarness();
  assert.equal(h.call('export', { org: 'acme', format: 'json' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('export', { org: 'acme', format: 'csv', from_seq: 0 }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('export', { org: 'acme', format: 'csv', from_seq: 3, to_seq: 2 }).error, 'OUT_OF_RANGE');
  const batch = Array.from({ length: 50 }, () => ({ actor: 'a', action: 'x', target_type: 't', target_id: '1' }));
  for (let i = 0; i < 11; i += 1) h.call('append_batch', { org: 'acme', events: batch });
  assert.equal(h.call('export', { org: 'acme', format: 'csv' }).error, 'RESOURCE_EXHAUSTED');
  assert.equal(h.call('export', { org: 'acme', format: 'csv', to_seq: 500 }).count, 500);
});
