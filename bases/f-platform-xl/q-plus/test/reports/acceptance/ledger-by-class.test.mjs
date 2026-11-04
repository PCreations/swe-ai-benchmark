import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createAcmeWorld, csvText } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const run = (args) => world.call('reports.ledger_by_class', args);

describe('reports.ledger_by_class (doc §5.7, §7.2)', () => {
  it('renders the balance by class and period in CSV, omitting zero lines', () => {
    const response = run({ org: 'acme', from_period: '2026-02', to_period: '2026-03', format: 'csv' });
    assert.deepEqual(response.params, { from_period: '2026-02', to_period: '2026-03', class: null, include_zero: false });
    assert.equal(response.row_count, 8);
    assert.equal(response.csv, csvText([
      'row_type,class,label,period,opening,debit,credit,closing',
      'detail,1,Capitaux,2026-02,-10000.00,0.00,0.00,-10000.00',
      'detail,1,Capitaux,2026-03,-10000.00,0.00,0.00,-10000.00',
      'subtotal,1,Capitaux,,-10000.00,0.00,0.00,-10000.00',
      'detail,4,Tiers,2026-03,0.00,0.00,45.00,-45.00',
      'subtotal,4,Tiers,,0.00,0.00,45.00,-45.00',
      'detail,5,Financier,2026-02,10000.00,1200.50,0.00,11200.50',
      'detail,5,Financier,2026-03,11200.50,0.00,0.00,11200.50',
      'subtotal,5,Financier,,10000.00,1200.50,0.00,11200.50',
      'detail,6,Charges,2026-03,0.00,45.00,0.00,45.00',
      'subtotal,6,Charges,,0.00,45.00,0.00,45.00',
      'detail,7,Produits,2026-02,0.00,0.00,1200.50,-1200.50',
      'detail,7,Produits,2026-03,-1200.50,0.00,0.00,-1200.50',
      'subtotal,7,Produits,,0.00,0.00,1200.50,-1200.50',
      'total,,,,0.00,1245.50,1245.50,0.00',
    ]));
  });

  it('computes the totals and the net income in JSON', () => {
    const response = run({ org: 'acme', from_period: '2026-01', to_period: '2026-03' });
    assert.deepEqual(response.totals, { opening_cents: 0, debit_cents: 1124550, credit_cents: 1124550, closing_cents: 0, net_income_cents: 115550 });
    assert.deepEqual(response.by_class[2], { class: 5, label: 'Financier', opening_cents: 0, debit_cents: 1120050, credit_cents: 0, closing_cents: 1120050 });
  });

  it('keeps zero lines on request and restricts to a class', () => {
    const response = run({ org: 'acme', from_period: '2026-02', to_period: '2026-03', class: 4, include_zero: true });
    assert.deepEqual(response.rows.map((row) => [row.period, row.closing_cents]), [['2026-02', 0], ['2026-03', -4500]]);
    assert.deepEqual(response.totals.net_income_cents, 0);
  });

  it('has no class without accounts', () => {
    assert.equal(run({ org: 'acme', from_period: '2026-02', to_period: '2026-03', class: 2, include_zero: true }).row_count, 0);
  });

  it('fails with OUT_OF_RANGE for more than 24 periods', () => {
    assert.deepEqual(run({ org: 'acme', from_period: '2024-01', to_period: '2026-01' }), { ok: false, error: 'OUT_OF_RANGE' });
  });

  it('fails with INVALID_ARGUMENT for a bad class or flag', () => {
    assert.deepEqual(run({ org: 'acme', from_period: '2026-01', to_period: '2026-02', class: 0 }), { ok: false, error: 'INVALID_ARGUMENT' });
    assert.deepEqual(run({ org: 'acme', from_period: '2026-01', to_period: '2026-02', include_zero: 'yes' }), { ok: false, error: 'INVALID_ARGUMENT' });
  });
});
