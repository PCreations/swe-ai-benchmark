import assert from 'node:assert/strict';
import { before, describe, it } from 'node:test';
import { createAcmeWorld } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const runSaved = (args) => world.call('reports.run_saved', { org: 'acme', ...args });
const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };

describe('reports.run_saved (doc §6.3)', () => {
  before(() => {
    world.must('reports.save_definition', { org: 'acme', definition_id: 'dash', report: 'dashboard', params: { from_month: '@month', to_month: '@month' } });
    world.must('reports.save_definition', { org: 'acme', definition_id: 'too-long', report: 'sla_compliance', params: { from_month: '@month-30', to_month: '@month' } });
    world.must('reports.save_definition', { org: 'acme', definition_id: 'emp', report: 'staff_hours', params: { from_week: '@week', to_week: '@week', employee_id: 'E9' } });
    world.must('reports.save_definition', { org: 'acme', definition_id: 'stock', report: 'stock_movements', params: { from_month: '2026-01', to_month: '2026-03' } });
  });

  it('runs a dashboard definition and records the run', () => {
    const response = runSaved({ definition_id: 'dash' });
    assert.equal(response.report, 'dashboard');
    assert.equal(response.run_id, 'RUN-000001');
    const definition = world.call('reports.list_definitions', { org: 'acme', report: 'dashboard' }).definitions[0];
    assert.equal(definition.run_count, 1);
    assert.equal(definition.last_run_at, '2026-11-15T12:00:00Z');
  });

  it('fails with NOT_FOUND for an unknown definition, before the composed-call checks', () => {
    assert.deepEqual(runSaved({ definition_id: 'nope' }), { ok: false, error: 'NOT_FOUND' });
    assert.deepEqual(runSaved({ definition_id: 'nope', format: 'csv', limit: 2 }), { ok: false, error: 'NOT_FOUND' });
  });

  it('fails with INVALID_ARGUMENT for a malformed or ill-composed call', () => {
    assert.deepEqual(runSaved({ definition_id: 'dash', limit: 2 }), INVALID);
    assert.deepEqual(runSaved({ definition_id: 'dash', cursor: 'r:1' }), INVALID);
    assert.deepEqual(runSaved({ definition_id: 'stock', format: 'csv', cursor: 'r:1' }), INVALID);
    assert.deepEqual(runSaved({ definition_id: 'stock', format: 'xml' }), INVALID);
    assert.deepEqual(runSaved({}), INVALID);
  });

  it('fails with OUT_OF_RANGE or NOT_FOUND from the report checks, recording nothing', () => {
    assert.deepEqual(runSaved({ definition_id: 'too-long' }), { ok: false, error: 'OUT_OF_RANGE' });
    assert.deepEqual(runSaved({ definition_id: 'emp' }), { ok: false, error: 'NOT_FOUND' });
    assert.deepEqual(runSaved({ definition_id: 'stock', cursor: 'r:6' }), { ok: false, error: 'OUT_OF_RANGE' });
    assert.equal(world.call('reports.history', { org: 'acme' }).runs.length, 1);
  });

  it('pages the composed call and records only the first page', () => {
    const first = runSaved({ definition_id: 'stock', limit: 3 });
    assert.equal(first.next_cursor, 'r:3');
    assert.equal(first.run_id, 'RUN-000002');
    const next = runSaved({ definition_id: 'stock', limit: 3, cursor: first.next_cursor });
    assert.equal(next.rows.length, 2);
    assert.equal(next.run_id, null);
    assert.equal(next.version, 1);
  });
});
