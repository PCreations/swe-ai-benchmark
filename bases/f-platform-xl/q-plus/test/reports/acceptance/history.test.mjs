import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createWorld } from '../helpers/acme-world.mjs';

function worldWithRuns(count) {
  const world = createWorld();
  const params = { from_month: '@month', to_month: '@month' };
  world.must('reports.save_definition', { org: 'acme', definition_id: 'd', report: 'dashboard', params });
  world.must('reports.save_definition', { org: 'acme', definition_id: 'bad', report: 'dashboard', params: { from_month: '@month', to_month: '@month-1' }, schedule: { every: 'day', start: '2026-11-15T00:00:00Z' } });
  for (let index = 0; index < count; index += 1) world.must('reports.run_saved', { org: 'acme', definition_id: 'd' });
  return world;
}

describe('reports.history (doc §6.5)', () => {
  it('keeps the 100 most recent executions without reusing numbers', () => {
    const world = worldWithRuns(101);
    const runs = [];
    let cursor;
    do {
      const page = world.call('reports.history', { org: 'acme', limit: 100, ...(cursor ? { cursor } : {}) });
      runs.push(...page.runs);
      cursor = page.next_cursor;
    } while (cursor);
    assert.equal(runs.length, 100);
    assert.equal(runs[0].run_id, 'RUN-000101');
    assert.equal(runs[99].run_id, 'RUN-000002');
    const definition = world.call('reports.list_definitions', { org: 'acme', scheduled: false }).definitions[0];
    assert.equal(definition.run_count, 101);
  });

  it('filters by definition, trigger and status', () => {
    const world = worldWithRuns(2);
    world.must('reports.run_due', { org: 'acme' }, '2026-11-16T00:00:00Z');
    const history = (args) => world.call('reports.history', { org: 'acme', ...args }).runs.map((run) => run.run_id);
    assert.deepEqual(history({ status: 'error' }), ['RUN-000003']);
    assert.deepEqual(history({ trigger: 'manual' }), ['RUN-000002', 'RUN-000001']);
    assert.deepEqual(history({ definition_id: 'bad', trigger: 'schedule', status: 'ok' }), []);
    assert.deepEqual(history({ cursor: 'RUN-0000000000002' }), ['RUN-000001']);
    assert.equal(world.call('reports.history', { org: 'acme', status: 'error' }).runs[0].error, 'OUT_OF_RANGE');
  });

  it('fails with NOT_FOUND for an unknown definition', () => {
    assert.deepEqual(worldWithRuns(0).call('reports.history', { org: 'acme', definition_id: 'zzz' }), { ok: false, error: 'NOT_FOUND' });
  });

  it('fails with INVALID_ARGUMENT', () => {
    const world = worldWithRuns(0);
    for (const args of [{ cursor: 'RUN-12345' }, { trigger: 'auto' }, { status: 'failed' }, { limit: 200 }]) {
      assert.deepEqual(world.call('reports.history', { org: 'acme', ...args }), { ok: false, error: 'INVALID_ARGUMENT' });
    }
  });
});
