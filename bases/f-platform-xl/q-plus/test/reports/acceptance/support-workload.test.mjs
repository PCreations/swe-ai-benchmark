import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createAcmeWorld, csvText } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const run = (args) => world.call('reports.support_workload', args);

describe('reports.support_workload (doc §5.4, §7.2)', () => {
  it('sorts by active tickets, the unassigned row last', () => {
    const response = run({ org: 'acme', sort: 'active' });
    assert.deepEqual(response.params, { created_from: null, created_to: null, sort: 'active' });
    assert.deepEqual(response.rows, [
      { assignee: 'agent2', tickets: 1, active: 1, resolved: 0, cancelled: 0, breached: 1, escalated: 0, avg_resolution_minutes: null, share_bp: 2500 },
      { assignee: 'agent7', tickets: 1, active: 0, resolved: 1, cancelled: 0, breached: 0, escalated: 0, avg_resolution_minutes: 60, share_bp: 2500 },
      { assignee: null, tickets: 2, active: 1, resolved: 0, cancelled: 1, breached: 2, escalated: 0, avg_resolution_minutes: null, share_bp: 5000 },
    ]);
    assert.deepEqual(response.totals, { tickets: 4, active: 2, resolved: 1, cancelled: 1, breached: 3, escalated: 0, avg_resolution_minutes: 60 });
    assert.equal(response.next_cursor, null);
  });

  it('sorts by breached then assignee', () => {
    const response = run({ org: 'acme', sort: 'breached' });
    assert.deepEqual(response.rows.map((row) => row.assignee), ['agent2', 'agent7', null]);
    assert.deepEqual(run({ org: 'acme' }).rows.map((row) => row.assignee), ['agent2', 'agent7', null]);
  });

  it('filters on the creation date and renders CSV', () => {
    const response = run({ org: 'acme', created_from: '2026-11-02', created_to: '@today', format: 'csv' });
    assert.equal(response.params.created_to, '2026-11-15');
    assert.equal(response.csv, csvText([
      'row_type,assignee,tickets,active,resolved,cancelled,breached,escalated,avg_resolution_minutes,share_pct',
      'detail,agent2,1,1,0,0,1,0,,33.33',
      'detail,agent7,1,0,1,0,0,0,60,33.33',
      'detail,,1,1,0,0,1,0,,33.33',
      'total,,3,2,1,0,2,0,60,',
    ]));
  });

  it('accepts a single bound', () => {
    assert.equal(run({ org: 'acme', created_to: '2026-10-31' }).row_count, 1);
  });

  it('fails with OUT_OF_RANGE for inverted bounds', () => {
    assert.deepEqual(run({ org: 'acme', created_from: '2026-11-03', created_to: '2026-11-02' }), { ok: false, error: 'OUT_OF_RANGE' });
  });

  it('fails with INVALID_ARGUMENT for a bad sort or a relative month as a date', () => {
    assert.deepEqual(run({ org: 'acme', sort: 'tickets' }), { ok: false, error: 'INVALID_ARGUMENT' });
    assert.deepEqual(run({ org: 'acme', created_from: '@month' }), { ok: false, error: 'INVALID_ARGUMENT' });
  });
});
