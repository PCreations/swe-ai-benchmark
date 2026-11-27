import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createWorld } from '../helpers/acme-world.mjs';

const PARAMS = { from_month: '@month', to_month: '@month' };

function scheduledWorld(definitions) {
  const world = createWorld();
  for (const [definitionId, schedule] of definitions) {
    world.must('reports.save_definition', { org: 'acme', definition_id: definitionId, report: 'dashboard', params: PARAMS, schedule }, '2026-01-01T00:00:00Z');
  }
  return world;
}

describe('reports.run_due (doc §6.4)', () => {
  it('processes by next_run then identifier and honours max_runs', () => {
    const world = scheduledWorld([
      ['b', { every: 'day', start: '2026-01-02T00:00:00Z' }],
      ['a', { every: 'day', start: '2026-01-02T00:00:00Z' }],
      ['c', { every: 'day', start: '2026-01-01T12:00:00Z' }],
    ]);
    const first = world.call('reports.run_due', { org: 'acme', max_runs: 2 }, '2026-01-02T00:00:00Z');
    assert.deepEqual(first.runs.map((run) => [run.definition_id, run.run_id, run.skipped]), [['c', 'RUN-000001', 0], ['a', 'RUN-000002', 0]]);
    assert.equal(first.next_due, '2026-01-02T00:00:00Z');
    const second = world.call('reports.run_due', { org: 'acme', max_runs: 2 }, '2026-01-02T00:00:00Z');
    assert.deepEqual(second.runs.map((run) => run.definition_id), ['b']);
    assert.equal(second.next_due, '2026-01-02T12:00:00Z');
  });

  it('counts skipped occurrences of a monthly schedule clamped to month ends', () => {
    const world = scheduledWorld([['m', { every: 'month', start: '2026-01-31T08:00:00Z' }]]);
    const response = world.call('reports.run_due', { org: 'acme' }, '2026-05-01T00:00:00Z');
    assert.equal(response.runs[0].scheduled_for, '2026-04-30T08:00:00Z');
    assert.equal(response.runs[0].skipped, 3);
    assert.equal(response.next_due, '2026-05-31T08:00:00Z');
  });

  it('does nothing when nothing is due, and has no next_due without schedules', () => {
    const world = scheduledWorld([['later', { every: 'week', start: '2026-02-01T00:00:00Z' }]]);
    assert.deepEqual(world.call('reports.run_due', { org: 'acme' }, '2026-01-15T00:00:00Z'), { ok: true, runs: [], next_due: '2026-02-01T00:00:00Z' });
    assert.deepEqual(world.call('reports.run_due', { org: 'empty' }), { ok: true, runs: [], next_due: null });
  });

  it('fails with INVALID_ARGUMENT', () => {
    const world = createWorld();
    for (const args of [{ org: 'acme', max_runs: 0 }, { org: 'acme', max_runs: 51 }, { org: 'acme', max_runs: '5' }, {}]) {
      assert.deepEqual(world.call('reports.run_due', args), { ok: false, error: 'INVALID_ARGUMENT' });
    }
  });
});
