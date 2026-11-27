import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHarness, seedDocScenario } from '../support/ledger-harness.mjs';

test('trial_balance: documented example', () => {
  const h = seedDocScenario(createHarness());
  assert.deepEqual(h.call('trial_balance', { org: 'acme', from: '2026-02', to: '2026-03' }), {
    ok: true, from: '2026-02', to: '2026-03',
    rows: [
      { account: '101', name: 'Capital', type: 'equity', opening: -1000000, debit: 0, credit: 0, closing: -1000000 },
      { account: '401', name: 'Fournisseurs', type: 'liability', opening: 0, debit: 0, credit: 4500, closing: -4500 },
      { account: '512', name: 'Banque', type: 'asset', opening: 1000000, debit: 120050, credit: 120050, closing: 1000000 },
      { account: '606', name: 'Achats non stockés', type: 'expense', opening: 0, debit: 4500, credit: 0, closing: 4500 },
      { account: '706', name: 'Prestations de services', type: 'revenue', opening: 0, debit: 120050, credit: 120050, closing: 0 },
    ],
    by_type: [
      { type: 'asset', opening: 1000000, debit: 120050, credit: 120050, closing: 1000000 },
      { type: 'liability', opening: 0, debit: 0, credit: 4500, closing: -4500 },
      { type: 'equity', opening: -1000000, debit: 0, credit: 0, closing: -1000000 },
      { type: 'revenue', opening: 0, debit: 120050, credit: 120050, closing: 0 },
      { type: 'expense', opening: 0, debit: 4500, credit: 0, closing: 4500 },
    ],
    totals: { opening_debit: 1000000, opening_credit: 1000000, debit: 244600, credit: 244600, closing_debit: 1004500, closing_credit: 1004500 },
    net_income: -4500,
  });
});

test('trial_balance: zero rows omitted unless include_zero, later lines ignored', () => {
  const h = seedDocScenario(createHarness());
  h.call('create_account', { org: 'acme', code: '108', name: 'Vide', type: 'equity' });
  const jan = h.call('trial_balance', { org: 'acme', from: '2026-01', to: '2026-01' });
  assert.deepEqual(jan.rows.map((r) => r.account), ['101', '512']);
  assert.equal(jan.net_income, 0);
  const all = h.call('trial_balance', { org: 'acme', from: '2026-01', to: '2026-01', include_zero: true });
  assert.deepEqual(all.rows.map((r) => r.account), ['101', '108', '401', '512', '606', '706']);
  assert.equal(all.by_type.length, 5);
});

test('trial_balance: INVALID_ARGUMENT and OUT_OF_RANGE', () => {
  const h = createHarness();
  assert.equal(h.call('trial_balance', { org: 'acme', from: '2026-02' }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('trial_balance', { org: 'acme', from: '2026-02', to: '2026-03', include_zero: 1 }).error, 'INVALID_ARGUMENT');
  assert.equal(h.call('trial_balance', { org: 'acme', from: '2026-03', to: '2026-02' }).error, 'OUT_OF_RANGE');
  assert.equal(h.call('trial_balance', { org: 'acme', from: '2024-01', to: '2026-01' }).error, 'OUT_OF_RANGE');
  const widest = h.call('trial_balance', { org: 'acme', from: '2024-01', to: '2025-12' });
  assert.deepEqual(widest.rows, []);
  assert.deepEqual(widest.totals, { opening_debit: 0, opening_credit: 0, debit: 0, credit: 0, closing_debit: 0, closing_credit: 0 });
});
