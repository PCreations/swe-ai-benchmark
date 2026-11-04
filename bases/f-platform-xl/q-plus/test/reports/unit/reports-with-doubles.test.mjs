import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createDoubles, ticket } from '../helpers/doubles.mjs';

describe('reports read the documented apis', () => {
  it('passes org, as_of and the optional category to itemValues', () => {
    const doubles = createDoubles({ categories: [{ category_id: 'A', name: 'A', parent_id: null, depth: 1 }] });
    doubles.call('reports.asset_valuation', { org: 'o', as_of: '2026-01-31' });
    doubles.call('reports.asset_valuation', { org: 'o', as_of: '2026-01-31', category_id: 'A' });
    const itemValues = doubles.calls.filter((entry) => entry[0] === 'itemValues');
    assert.deepEqual(itemValues, [['itemValues', 'o', '2026-01-31'], ['itemValues', 'o', '2026-01-31', 'A']]);
  });

  it('groups items of a third-level category under their root', () => {
    const categories = [
      { category_id: 'R', name: 'Root', parent_id: null, depth: 1 },
      { category_id: 'M', name: 'Mid', parent_id: 'R', depth: 2 },
      { category_id: 'L', name: 'Leaf', parent_id: 'M', depth: 3 },
    ];
    const item = { item_id: 'I', name: 'I', category_id: 'L', in_service_date: '2026-01-01', method: 'none', cost_cents: 0, accumulated_cents: 0, book_value_cents: 0 };
    const doubles = createDoubles({ categories, itemValues: () => [item] });
    const response = doubles.call('reports.asset_valuation', { org: 'o', group_by: 'root' });
    assert.deepEqual(response.rows, [{ category_id: 'R', name: 'Root', depth: 1, count: 1, cost_cents: 0, accumulated_cents: 0, book_value_cents: 0, depreciation_bp: null }]);
    assert.equal(response.by_method[2].count, 1);
  });

  it('filters movements by item and window through listMovements', () => {
    const doubles = createDoubles({ items: ['EQ'] });
    doubles.call('reports.stock_movements', { org: 'o', from_month: '2026-12', to_month: '2026-12', item_id: 'EQ' });
    assert.deepEqual(doubles.calls.at(-1), ['listMovements', 'o', { from: '2026-12-01T00:00:00Z', to: '2027-01-01T00:00:00Z', item_id: 'EQ' }]);
    assert.deepEqual(doubles.calls.at(-2), ['getItem', 'o', 'EQ', '2026-11-15']);
  });

  it('counts every status bucket and escalations in the workload', () => {
    const tickets = [
      ticket({ ticket_id: 'A', status: 'new', assignee: 'x', escalation_level: 2, sla_met: false }),
      ticket({ ticket_id: 'B', status: 'pending', assignee: 'x' }),
      ticket({ ticket_id: 'C', status: 'closed', assignee: 'y', resolved_at: '2026-11-03T00:00:00Z', resolution: { state: 'met', elapsed_minutes: 31 } }),
      ticket({ ticket_id: 'D', status: 'resolved', assignee: 'y', resolved_at: '2026-11-04T00:00:00Z', resolution: { state: 'breached', elapsed_minutes: 40 }, sla_met: false }),
    ];
    const doubles = createDoubles({ tickets });
    const response = doubles.call('reports.support_workload', { org: 'o', sort: 'active' });
    assert.deepEqual(response.rows, [
      { assignee: 'x', tickets: 2, active: 2, resolved: 0, cancelled: 0, breached: 1, escalated: 1, avg_resolution_minutes: null, share_bp: 5000 },
      { assignee: 'y', tickets: 2, active: 0, resolved: 2, cancelled: 0, breached: 1, escalated: 0, avg_resolution_minutes: 36, share_bp: 5000 },
    ]);
    assert.deepEqual(doubles.calls.at(-1), ['tickets', 'o', '2026-11-15T12:00:00Z']);
  });

  it('values payroll with the current rate of the employee', () => {
    const doubles = createDoubles({
      employees: [{ employee_id: 'E', name: 'Ann', status: 'inactive', contract_minutes: 60, hourly_rate_cents: 1000 }],
      weeklyHours: [{ employee_id: 'E', week: '2026-W10', worked_minutes: 0, regular_minutes: 0, overtime_minutes: 0, shift_count: 1 }],
    });
    const response = doubles.call('reports.payroll_cost', { org: 'o', from_week: '2026-W10', to_week: '2026-W10', group_by: 'employee' });
    assert.equal(response.rows[0].avg_hourly_cost_cents, null);
    assert.equal(response.rows[0].name, 'Ann');
  });

  it('chains ledger openings from balanceAt at the end of the previous month', () => {
    const doubles = createDoubles({
      accounts: [{ code: '601', name: 'C', type: 'expense', normal: 'debit', status: 'archived' }],
      balanceAt: (org, code, date) => (date === '2025-12-31' ? 700 : 0),
      periodBalances: [{ account: '601', period: '2026-02', debit: 50, credit: 20, net: 30 }],
    });
    const response = doubles.call('reports.ledger_by_class', { org: 'o', from_period: '2026-01', to_period: '2026-02' });
    assert.deepEqual(response.rows.map((row) => [row.period, row.opening_cents, row.closing_cents]), [['2026-01', 700, 700], ['2026-02', 700, 730]]);
    assert.equal(response.totals.net_income_cents, -30);
  });

  it('propagates an unexpected failure of a read module during run_due', () => {
    const doubles = createDoubles({ itemValues: () => { throw new TypeError('broken'); } });
    doubles.call('reports.save_definition', { org: 'o', definition_id: 'd', report: 'asset_valuation', params: {}, schedule: { every: 'day', start: '2026-11-15T12:00:00Z' } });
    assert.throws(() => doubles.call('reports.run_due', { org: 'o' }), TypeError);
  });
});
