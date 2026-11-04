import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createAcmeWorld, csvText } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const run = (args) => world.call('reports.dashboard', args);
const EMPTY_ACTIVITY = { tickets_created: 0, tickets_sla_met: 0, sla_compliance_bp: null, worked_minutes: 0, overtime_minutes: 0 };

describe('reports.dashboard (doc §5.8, §7.2)', () => {
  it('crosses the four modules month by month', () => {
    const response = run({ org: 'acme', from_month: '2026-01', to_month: '2026-03' });
    assert.equal(response.row_count, 3);
    assert.equal(response.next_cursor, null);
    assert.deepEqual(response.rows, [
      { month: '2026-01', assets_count: 4, assets_book_value_cents: 1222000, stock_movements: 5, ...EMPTY_ACTIVITY, revenue_cents: 0, expense_cents: 0, net_income_cents: 0 },
      { month: '2026-02', assets_count: 3, assets_book_value_cents: 1180000, stock_movements: 3, ...EMPTY_ACTIVITY, revenue_cents: 120050, expense_cents: 0, net_income_cents: 120050 },
      { month: '2026-03', assets_count: 3, assets_book_value_cents: 1138000, stock_movements: 1, ...EMPTY_ACTIVITY, revenue_cents: 0, expense_cents: 4500, net_income_cents: -4500 },
    ]);
    assert.deepEqual(response.totals, {
      assets_count: 3, assets_book_value_cents: 1138000, stock_movements: 9, ...EMPTY_ACTIVITY,
      revenue_cents: 120050, expense_cents: 4500, net_income_cents: 115550,
    });
  });

  it('renders the current month in CSV', () => {
    const response = run({ org: 'acme', from_month: '@month', to_month: '@month', format: 'csv' });
    assert.deepEqual(response.params, { from_month: '2026-11', to_month: '2026-11' });
    assert.equal(response.csv, csvText([
      'row_type,month,assets_count,assets_book_value,stock_movements,tickets_created,tickets_sla_met,sla_compliance_pct,worked_hours,overtime_hours,revenue,expense,net_income',
      'detail,2026-11,3,9000.00,0,3,1,33.33,63.50,9.00,0.00,0.00,0.00',
      'total,,3,9000.00,0,3,1,33.33,63.50,9.00,0.00,0.00,0.00',
    ]));
  });

  it('assigns W44 to October through its Thursday', () => {
    assert.equal(run({ org: 'acme', from_month: '2026-10', to_month: '2026-10' }).rows[0].worked_minutes, 240);
  });

  it('fails with OUT_OF_RANGE beyond 12 months', () => {
    assert.deepEqual(run({ org: 'acme', from_month: '2026-01', to_month: '2027-01' }), { ok: false, error: 'OUT_OF_RANGE' });
  });

  it('fails with INVALID_ARGUMENT with limit or cursor', () => {
    assert.deepEqual(run({ org: 'acme', from_month: '2026-01', to_month: '2026-01', limit: 5 }), { ok: false, error: 'INVALID_ARGUMENT' });
    assert.deepEqual(run({ org: 'acme', from_month: '2026-01', to_month: '2026-01', cursor: 'r:1' }), { ok: false, error: 'INVALID_ARGUMENT' });
  });
});
