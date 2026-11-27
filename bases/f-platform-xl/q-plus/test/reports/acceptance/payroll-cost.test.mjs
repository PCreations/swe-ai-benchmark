import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createAcmeWorld, csvText } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const run = (args) => world.call('reports.payroll_cost', args);

describe('reports.payroll_cost (doc §5.6, §7.2)', () => {
  it('estimates the cost by week with per-couple roundings', () => {
    assert.deepEqual(run({ org: 'acme', from_week: '@week-2', to_week: '@week', employer_charge_bp: 4200 }), {
      ok: true, report: 'payroll_cost', generated_at: '2026-11-15T12:00:00Z',
      params: { from_week: '2026-W44', to_week: '2026-W46', overtime_premium_pct: 125, employer_charge_bp: 4200, group_by: 'week' },
      format: 'json', row_count: 3,
      rows: [
        { week: '2026-W44', lines: 1, worked_minutes: 240, overtime_minutes: 0, regular_pay_cents: 6000, overtime_pay_cents: 0, gross_cents: 6000, charges_cents: 2520, cost_cents: 8520, avg_hourly_cost_cents: 2130 },
        { week: '2026-W45', lines: 2, worked_minutes: 3570, overtime_minutes: 540, regular_pay_cents: 71100, overtime_pay_cents: 16875, gross_cents: 87975, charges_cents: 36950, cost_cents: 124925, avg_hourly_cost_cents: 2100 },
        { week: '2026-W46', lines: 1, worked_minutes: 240, overtime_minutes: 0, regular_pay_cents: 4800, overtime_pay_cents: 0, gross_cents: 4800, charges_cents: 2016, cost_cents: 6816, avg_hourly_cost_cents: 1704 },
      ],
      next_cursor: null,
      totals: { lines: 4, worked_minutes: 4050, overtime_minutes: 540, regular_pay_cents: 81900, overtime_pay_cents: 16875, gross_cents: 98775, charges_cents: 41486, cost_cents: 140261, avg_hourly_cost_cents: 2078 },
    });
  });

  it('groups by employee in CSV', () => {
    const response = run({ org: 'acme', from_week: '@week-2', to_week: '@week', group_by: 'employee', format: 'csv' });
    assert.equal(response.row_count, 2);
    assert.equal(response.csv, csvText([
      'row_type,employee_id,name,lines,worked_hours,overtime_hours,regular_pay,overtime_pay,gross,charges,cost,avg_hourly_cost',
      'detail,E1,"Zoé ""La"" Martin,",2,48.00,9.00,585.00,168.75,753.75,0.00,753.75,15.70',
      'detail,E2,Paul,2,19.50,0.00,234.00,0.00,234.00,0.00,234.00,12.00',
      'total,,,4,67.50,9.00,819.00,168.75,987.75,0.00,987.75,14.63',
    ]));
  });

  it('groups by week in CSV with an empty week on the total', () => {
    const response = run({ org: 'acme', from_week: '2026-W46', to_week: '2026-W46', format: 'csv', overtime_premium_pct: 300 });
    assert.equal(response.csv, csvText([
      'row_type,week,lines,worked_hours,overtime_hours,regular_pay,overtime_pay,gross,charges,cost,avg_hourly_cost',
      'detail,2026-W46,1,4.00,0.00,48.00,0.00,48.00,0.00,48.00,12.00',
      'total,,1,4.00,0.00,48.00,0.00,48.00,0.00,48.00,12.00',
    ]));
  });

  it('gives a null average without worked minutes', () => {
    const response = run({ org: 'acme', from_week: '2026-W01', to_week: '2026-W02' });
    assert.equal(response.totals.avg_hourly_cost_cents, null);
    assert.equal(response.row_count, 0);
  });

  it('fails with OUT_OF_RANGE beyond 26 weeks', () => {
    assert.deepEqual(run({ org: 'acme', from_week: '2026-W01', to_week: '2026-W27' }), { ok: false, error: 'OUT_OF_RANGE' });
  });

  it('fails with INVALID_ARGUMENT for out-of-bounds rates', () => {
    for (const extra of [{ overtime_premium_pct: 99 }, { employer_charge_bp: 10001 }, { overtime_premium_pct: 1.5 }, { group_by: 'day' }]) {
      assert.deepEqual(run({ org: 'acme', from_week: '2026-W01', to_week: '2026-W02', ...extra }), { ok: false, error: 'INVALID_ARGUMENT' });
    }
  });
});
