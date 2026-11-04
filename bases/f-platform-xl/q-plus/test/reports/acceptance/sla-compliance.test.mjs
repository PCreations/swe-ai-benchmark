import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createAcmeWorld, csvText } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const run = (args) => world.call('reports.sla_compliance', args);

describe('reports.sla_compliance (doc §5.3, §7.2)', () => {
  it('counts SLA states by creation month and priority, in CSV', () => {
    const response = run({ org: 'acme', from_month: '@month-1', to_month: '@month', format: 'csv' });
    assert.deepEqual(response.params, { from_month: '2026-10', to_month: '2026-11', priority: null });
    assert.equal(response.row_count, 4);
    assert.equal(response.csv, csvText([
      'row_type,month,priority,tickets,fr_met,fr_breached,res_met,res_breached,sla_met,compliance_pct,avg_resolution_minutes',
      'detail,2026-10,normal,1,0,1,0,1,0,0.00,',
      'subtotal,2026-10,,1,0,1,0,1,0,0.00,',
      'detail,2026-11,low,1,0,1,0,0,0,0.00,',
      'detail,2026-11,high,1,1,0,1,0,1,100.00,60',
      'detail,2026-11,urgent,1,0,1,0,1,0,0.00,',
      'subtotal,2026-11,,3,1,2,1,1,1,33.33,60',
      'total,,,4,1,3,1,2,1,25.00,60',
    ]));
  });

  it('renders JSON rows, by_month subtotals and totals', () => {
    const response = run({ org: 'acme', from_month: '2026-11', to_month: '2026-11' });
    assert.deepEqual(response.rows[1], {
      month: '2026-11', priority: 'high', tickets: 1, first_response_met: 1, first_response_breached: 0,
      resolution_met: 1, resolution_breached: 0, sla_met: 1, compliance_bp: 10000, avg_resolution_minutes: 60,
    });
    assert.deepEqual(response.by_month, [{
      month: '2026-11', tickets: 3, first_response_met: 1, first_response_breached: 2, resolution_met: 1,
      resolution_breached: 1, sla_met: 1, compliance_bp: 3333, avg_resolution_minutes: 60,
    }]);
    assert.equal(response.totals.compliance_bp, 3333);
  });

  it('filters by current priority', () => {
    const response = run({ org: 'acme', from_month: '2026-10', to_month: '2026-11', priority: 'urgent' });
    assert.deepEqual(response.rows.map((row) => row.priority), ['urgent']);
  });

  it('gives null ratios for an empty population', () => {
    const response = run({ org: 'acme', from_month: '2026-01', to_month: '2026-02' });
    assert.equal(response.row_count, 0);
    assert.equal(response.totals.compliance_bp, null);
    assert.equal(response.totals.avg_resolution_minutes, null);
  });

  it('fails with OUT_OF_RANGE for an inverted or too long interval', () => {
    assert.deepEqual(run({ org: 'acme', from_month: '2026-11', to_month: '2026-10' }), { ok: false, error: 'OUT_OF_RANGE' });
    assert.deepEqual(run({ org: 'acme', from_month: '2024-01', to_month: '2026-01' }), { ok: false, error: 'OUT_OF_RANGE' });
  });

  it('fails with INVALID_ARGUMENT for an unknown priority', () => {
    assert.deepEqual(run({ org: 'acme', from_month: '2026-10', to_month: '2026-11', priority: 'max' }), { ok: false, error: 'INVALID_ARGUMENT' });
  });
});
