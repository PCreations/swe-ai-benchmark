import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createAcmeWorld, DOC_AT } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const AT_16 = '2026-11-16T07:00:00Z';
const AT_31 = '2026-12-31T00:00:00Z';

describe('definitions, executions and schedules (doc §6, §7.3)', () => {
  it('saves a scheduled definition with a normalized title', () => {
    const response = world.call('reports.save_definition', {
      org: 'acme', definition_id: 'weekly-hours', report: 'staff_hours', title: '  Heures   hebdo ',
      params: { from_week: '@week-1', to_week: '@week' }, schedule: { every: 'week', start: '2026-11-02T06:00:00Z' },
    });
    assert.deepEqual(response, { ok: true, definition: {
      definition_id: 'weekly-hours', report: 'staff_hours', title: 'Heures hebdo',
      params: { from_week: '@week-1', to_week: '@week' }, version: 1,
      schedule: { every: 'week', start: '2026-11-02T06:00:00Z', next_run: '2026-11-16T06:00:00Z' },
      created_at: DOC_AT, updated_at: DOC_AT, run_count: 0, last_run_at: null,
    } });
  });

  it('refuses params missing a mandatory field', () => {
    const response = world.call('reports.save_definition', { org: 'acme', definition_id: 'weekly-hours', report: 'staff_hours', params: { from_week: '@week-1' } });
    assert.deepEqual(response, { ok: false, error: 'INVALID_ARGUMENT' });
  });

  it('saves unscheduled and monthly definitions', () => {
    const sla = world.call('reports.save_definition', { org: 'acme', definition_id: 'sla', report: 'sla_compliance', params: { from_month: '@month', to_month: '@month' } });
    assert.equal(sla.definition.title, 'sla');
    assert.equal(sla.definition.schedule, null);
    const stock = world.call('reports.save_definition', {
      org: 'acme', definition_id: 'stock', report: 'stock_movements',
      params: { from_month: '@month-30', to_month: '@month' }, schedule: { every: 'month', start: '2026-01-31T00:00:00Z' },
    });
    assert.deepEqual(stock.definition.schedule, { every: 'month', start: '2026-01-31T00:00:00Z', next_run: '2026-11-30T00:00:00Z' });
  });

  it('runs a saved definition manually and records it', () => {
    const response = world.call('reports.run_saved', { org: 'acme', definition_id: 'sla', format: 'csv' });
    assert.equal(response.report, 'sla_compliance');
    assert.deepEqual(response.params, { from_month: '2026-11', to_month: '2026-11', priority: null });
    assert.equal(response.row_count, 3);
    assert.equal(response.definition_id, 'sla');
    assert.equal(response.version, 1);
    assert.equal(response.run_id, 'RUN-000001');
  });

  it('records the first page only, not the next ones', () => {
    const first = world.call('reports.run_saved', { org: 'acme', definition_id: 'weekly-hours', limit: 1 });
    assert.deepEqual(first.params, { from_week: '2026-W45', to_week: '2026-W46', employee_id: null, status: null });
    assert.equal(first.row_count, 3);
    assert.deepEqual(first.rows.map((row) => `${row.employee_id}/${row.week}`), ['E1/2026-W45']);
    assert.equal(first.next_cursor, 'r:1');
    assert.equal(first.run_id, 'RUN-000002');
    const next = world.call('reports.run_saved', { org: 'acme', definition_id: 'weekly-hours', limit: 1, cursor: 'r:1' });
    assert.deepEqual(next.rows.map((row) => `${row.employee_id}/${row.week}`), ['E2/2026-W45']);
    assert.equal(next.next_cursor, 'r:2');
    assert.equal(next.run_id, null);
  });

  it('runs the due definitions once', () => {
    assert.deepEqual(world.call('reports.run_due', { org: 'acme' }, AT_16), {
      ok: true,
      runs: [{
        run_id: 'RUN-000003', definition_id: 'weekly-hours', version: 1, report: 'staff_hours', trigger: 'schedule',
        scheduled_for: '2026-11-16T06:00:00Z', at: AT_16, status: 'ok', error: null, row_count: 1, skipped: 0,
      }],
      next_due: '2026-11-23T06:00:00Z',
    });
    assert.deepEqual(world.call('reports.run_due', { org: 'acme' }, AT_16), { ok: true, runs: [], next_due: '2026-11-23T06:00:00Z' });
  });

  it('skips missed occurrences and records failed reports', () => {
    assert.deepEqual(world.call('reports.run_due', { org: 'acme' }, AT_31), {
      ok: true,
      runs: [
        { run_id: 'RUN-000004', definition_id: 'weekly-hours', version: 1, report: 'staff_hours', trigger: 'schedule',
          scheduled_for: '2026-12-28T06:00:00Z', at: AT_31, status: 'ok', error: null, row_count: 0, skipped: 5 },
        { run_id: 'RUN-000005', definition_id: 'stock', version: 1, report: 'stock_movements', trigger: 'schedule',
          scheduled_for: '2026-12-31T00:00:00Z', at: AT_31, status: 'error', error: 'OUT_OF_RANGE', row_count: null, skipped: 1 },
      ],
      next_due: '2027-01-04T06:00:00Z',
    });
  });

  it('pages the history from the most recent run', () => {
    const first = world.call('reports.history', { org: 'acme', limit: 3 }, AT_31);
    assert.deepEqual(first.runs.map((run) => run.run_id), ['RUN-000005', 'RUN-000004', 'RUN-000003']);
    assert.equal(first.next_cursor, 'RUN-000003');
    assert.deepEqual(world.call('reports.history', { org: 'acme', limit: 3, cursor: 'RUN-000003' }, AT_31), {
      ok: true,
      runs: [
        { run_id: 'RUN-000002', definition_id: 'weekly-hours', version: 1, report: 'staff_hours', trigger: 'manual',
          scheduled_for: null, at: DOC_AT, status: 'ok', error: null, row_count: 3 },
        { run_id: 'RUN-000001', definition_id: 'sla', version: 1, report: 'sla_compliance', trigger: 'manual',
          scheduled_for: null, at: DOC_AT, status: 'ok', error: null, row_count: 3 },
      ],
      next_cursor: null,
    });
  });

  it('replaces a definition keeping its creation and run statistics', () => {
    const response = world.call('reports.save_definition', {
      org: 'acme', definition_id: 'sla', report: 'sla_compliance',
      params: { from_month: '@month', to_month: '@month', priority: 'high' }, replace: true,
    }, AT_31);
    assert.deepEqual(response, { ok: true, definition: {
      definition_id: 'sla', report: 'sla_compliance', title: 'sla',
      params: { from_month: '@month', to_month: '@month', priority: 'high' }, version: 2, schedule: null,
      created_at: DOC_AT, updated_at: AT_31, run_count: 1, last_run_at: DOC_AT,
    } });
  });

  it('refuses to replace an unknown definition', () => {
    const response = world.call('reports.save_definition', {
      org: 'acme', definition_id: 'nouveau', report: 'dashboard', params: { from_month: '@month', to_month: '@month' }, replace: true,
    }, AT_31);
    assert.deepEqual(response, { ok: false, error: 'NOT_FOUND' });
  });

  it('lists the definitions with their statistics', () => {
    const response = world.call('reports.list_definitions', { org: 'acme' }, AT_31);
    assert.deepEqual(response.definitions.map((definition) => [definition.definition_id, definition.run_count]), [
      ['sla', 1], ['stock', 1], ['weekly-hours', 3],
    ]);
    assert.equal(response.definitions[1].schedule.next_run, '2027-01-31T00:00:00Z');
    assert.equal(response.next_cursor, null);
  });

  it('survives a restart from its snapshot', () => {
    const state = JSON.parse(JSON.stringify(world.modules.reports.snapshot()));
    const restarted = createAcmeWorld(state);
    for (const [op, args] of [
      ['reports.list_definitions', { org: 'acme' }],
      ['reports.history', { org: 'acme' }],
      ['reports.run_due', { org: 'acme' }],
    ]) {
      assert.deepEqual(restarted.call(op, args, '2027-01-10T00:00:00Z'), world.call(op, args, '2027-01-10T00:00:00Z'), op);
    }
  });
});
