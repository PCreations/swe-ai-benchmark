import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, line, seedAccounts, seedDocScenario } from '../support/ledger-harness.mjs';

const FEB = { org: 'acme', from: '2026-02-01', to: '2026-02-28' };

test('export json: documented complete example', () => {
  const h = seedDocScenario(createHarness());
  const r = h.call('export', { ...FEB, format: 'json' });
  const expected = '{"org":"acme","from":"2026-02-01","to":"2026-02-28","entries":[{"number":2,"date":"2026-02-10","entry_id":"E2","memo":"Facture \\"F-12\\"","reverses":null,"lines":[{"line":1,"account":"512","side":"debit","amount":120050,"label":"Client Durand"},{"line":2,"account":"706","side":"credit","amount":120050,"label":""}]},{"number":3,"date":"2026-02-15","entry_id":"E3","memo":"","reverses":null,"lines":[{"line":1,"account":"606","side":"debit","amount":4500,"label":""},{"line":2,"account":"401","side":"credit","amount":4500,"label":""}]}],"totals":{"entries":2,"lines":4,"debit":124550,"credit":124550}}';
  assert.equal(r.content, expected);
  assert.deepEqual({ ...r, content: undefined }, {
    ok: true, format: 'json', entry_count: 2, line_count: 4, debit_total: 124550, credit_total: 124550, content: undefined,
  });
  assert.deepEqual(JSON.parse(r.content).totals, { entries: 2, lines: 4, debit: 124550, credit: 124550 });
});

test('export json: reverses and backslashes', () => {
  const h = seedDocScenario(createHarness());
  h.call('create_entry', { org: 'acme', entry_id: 'B', date: '2026-03-05', memo: 'a\\b', post: true, lines: [line('512', 'debit', 1, 'é'), line('101', 'credit', 1)] });
  const r = h.call('export', { org: 'acme', from: '2026-03-01', to: '2026-03-31', format: 'json' });
  assert.ok(r.content.includes('"entry_id":"R2","memo":"Extourne de E2","reverses":"E2"'));
  assert.ok(r.content.includes('"memo":"a\\\\b"'));
  assert.equal(JSON.parse(r.content).entries[1].lines[0].label, 'é');
});

test('export csv: header, quoting, amounts in units and CRLF', () => {
  const h = seedDocScenario(createHarness());
  const r = h.call('export', { org: 'acme', from: '2026-01-01', to: '2026-02-10', format: 'csv' });
  assert.equal(r.content, [
    'number,date,entry_id,memo,line,account,label,debit,credit',
    '1,2026-01-05,E1,"Apport, initial",1,512,,10000.00,',
    '1,2026-01-05,E1,"Apport, initial",2,101,,,10000.00',
    '2,2026-02-10,E2,"Facture ""F-12""",1,512,Client Durand,1200.50,',
    '2,2026-02-10,E2,"Facture ""F-12""",2,706,,,1200.50',
  ].map((row) => `${row}\r\n`).join(''));
  const empty = h.call('export', { org: 'acme', from: '2025-01-01', to: '2025-01-31', format: 'csv' });
  assert.equal(empty.content, 'number,date,entry_id,memo,line,account,label,debit,credit\r\n');
  assert.equal(empty.entry_count, 0);
});

test('export fixed: documented line, trailer and code point widths', () => {
  const h = seedDocScenario(createHarness());
  const r = h.call('export', { ...FEB, format: 'fixed' });
  const rows = r.content.split('\n');
  assert.equal(rows.length, 6);
  assert.equal(rows[5], '');
  assert.equal(rows[0], 'L0000000220260210E2                                      001512     D000000000120050Facture "F-12"                          Client Durand                 ');
  assert.equal(rows[4], `T0000000200000004000000000124550000000000124550${' '.repeat(107)}`);
  for (const row of rows.slice(0, 5)) assert.equal(Array.from(row).length, 154);
  assert.equal(Array.from(rows[1])[68], 'C');
  assert.equal(Array.from(rows[2])[68], 'D');
  const empty = h.call('export', { org: 'acme', from: '2025-01-01', to: '2025-01-31', format: 'fixed' });
  assert.equal(empty.content, `T${'0'.repeat(46)}${' '.repeat(107)}\n`);
});

test('export fixed: truncates long texts by code points', () => {
  const h = createHarness();
  seedAccounts(h);
  h.call('create_entry', { org: 'acme', entry_id: 'L'.repeat(40), date: '2026-02-01', memo: '😀'.repeat(50), post: true, lines: [line('512', 'debit', 1, 'é'.repeat(60)), line('101', 'credit', 1)] });
  const rows = h.call('export', { ...FEB, format: 'fixed' }).content.split('\n');
  const chars = Array.from(rows[0]);
  assert.equal(chars.length, 154);
  assert.equal(chars.slice(84, 124).join(''), '😀'.repeat(40));
  assert.equal(chars.slice(124).join(''), 'é'.repeat(30));
});

test('export: INVALID_ARGUMENT, OUT_OF_RANGE', () => {
  const h = createHarness();
  assert.equal(h.call('export', { ...FEB, format: 'xml' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('export', { org: 'acme', format: 'csv', from: '2026-02-01' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('export', { org: 'acme', format: 'csv', from: '2026-03-01', to: '2026-02-01' }).error, 'OUT_OF_RANGE');
});

test('export: RESOURCE_EXHAUSTED beyond 5000 lines', () => {
  const h = createHarness();
  seedAccounts(h);
  const lines = Array.from({ length: 50 }, (_, i) => line(i % 2 === 0 ? '512' : '101', i % 2 === 0 ? 'debit' : 'credit', 1));
  for (let i = 0; i < 100; i += 1) {
    h.call('create_entry', { org: 'acme', entry_id: `E${i}`, date: '2026-02-01', post: true, lines });
  }
  assert.equal(h.call('export', { ...FEB, format: 'csv' }).line_count, 5000);
  h.call('create_entry', { org: 'acme', entry_id: 'X', date: '2026-02-02', post: true, lines: [line('512', 'debit', 1), line('101', 'credit', 1)] });
  assert.equal(h.call('export', { ...FEB, format: 'csv' }).error, 'RESOURCE_EXHAUSTED');
});
