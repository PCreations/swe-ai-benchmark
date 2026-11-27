import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, line, seedDocScenario } from '../support/ledger-harness.mjs';

function scenario() {
  const h = seedDocScenario(createHarness());
  h.call('create_entry', { org: 'acme', entry_id: 'D', date: '2026-02-20', lines: [line('512', 'debit', 7), line('101', 'credit', 7)] });
  return h;
}

test('api exposes exactly the documented read functions', () => {
  const { api } = createHarness().module;
  assert.deepEqual(Object.keys(api).sort(), ['accounts', 'balanceAt', 'closedThrough', 'periodBalances', 'postedLines']);
});

test('api.closedThrough and api.accounts', () => {
  const { api } = scenario().module;
  assert.equal(api.closedThrough('acme'), '2026-01');
  assert.equal(api.closedThrough('nobody'), null);
  assert.deepEqual(api.accounts('acme')[0], { code: '101', name: 'Capital', type: 'equity', normal: 'credit', status: 'active' });
  assert.deepEqual(api.accounts('acme').map((a) => a.code), ['101', '401', '512', '606', '706']);
  assert.deepEqual(api.accounts('nobody'), []);
});

test('api.balanceAt ignores drafts and later lines', () => {
  const { api } = scenario().module;
  assert.equal(api.balanceAt('acme', '512', '2026-01-31'), 1000000);
  assert.equal(api.balanceAt('acme', '512', '2026-02-28'), 1120050);
  assert.equal(api.balanceAt('acme', '512', '2026-03-02'), 1000000);
  assert.equal(api.balanceAt('acme', '999', '2026-03-02'), 0);
});

test('api.periodBalances groups by account and period', () => {
  const { api } = scenario().module;
  assert.deepEqual(api.periodBalances('acme', '2026-02', '2026-03'), [
    { account: '401', period: '2026-02', debit: 0, credit: 4500, net: -4500 },
    { account: '512', period: '2026-02', debit: 120050, credit: 0, net: 120050 },
    { account: '512', period: '2026-03', debit: 0, credit: 120050, net: -120050 },
    { account: '606', period: '2026-02', debit: 4500, credit: 0, net: 4500 },
    { account: '706', period: '2026-02', debit: 0, credit: 120050, net: -120050 },
    { account: '706', period: '2026-03', debit: 120050, credit: 0, net: 120050 },
  ]);
});

test('api.postedLines returns fresh sorted lines', () => {
  const h = scenario();
  const lines = h.module.api.postedLines('acme', '2026-02-01', '2026-03-31');
  assert.deepEqual(lines[0], { date: '2026-02-10', number: 2, entry_id: 'E2', line: 1, account: '512', side: 'debit', amount: 120050 });
  assert.deepEqual(lines.map((l) => `${l.entry_id}/${l.line}`), ['E2/1', 'E2/2', 'E3/1', 'E3/2', 'R2/1', 'R2/2']);
  lines[0].amount = 0;
  assert.equal(h.module.api.postedLines('acme', '2026-02-01', '2026-02-10')[0].amount, 120050);
});
