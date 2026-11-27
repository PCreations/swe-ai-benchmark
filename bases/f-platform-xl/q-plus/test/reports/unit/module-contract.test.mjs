import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createModule } from '../../../src/modules/reports/index.mjs';

function moduleWithCounter(initialState) {
  const counter = { dirty: 0 };
  const module = createModule({ initialState, markDirty: () => { counter.dirty += 1; }, resolveModule: () => ({}) });
  const call = (op, args) => module.handlers[op](args, { id: 'r', period: null, at: '2026-11-15T12:00:00Z', op, args });
  return { module, counter, call };
}

describe('module contract', () => {
  it('exposes id, the thirteen handlers, snapshot and api', () => {
    const { module } = moduleWithCounter(undefined);
    assert.equal(module.id, 'reports');
    assert.equal(Object.keys(module.handlers).length, 13);
    assert.deepEqual(module.api, {});
    assert.deepEqual(module.snapshot(), { orgs: {} });
  });

  it('marks the state dirty after successful writes only', () => {
    const { counter, call } = moduleWithCounter(undefined);
    const args = { org: 'o', definition_id: 'd', report: 'support_workload', params: {} };
    assert.equal(call('reports.save_definition', args).ok, true);
    assert.equal(call('reports.save_definition', args).ok, false);
    assert.equal(call('reports.list_definitions', { org: 'o' }).ok, true);
    assert.equal(counter.dirty, 1);
  });

  it('restarts from a JSON snapshot with the same behaviour', () => {
    const first = moduleWithCounter(undefined);
    first.call('reports.save_definition', { org: 'o', definition_id: 'd', report: 'support_workload', params: {} });
    const snapshot = JSON.parse(JSON.stringify(first.module.snapshot()));
    const second = moduleWithCounter(snapshot);
    assert.deepEqual(second.call('reports.list_definitions', { org: 'o' }), first.call('reports.list_definitions', { org: 'o' }));
    assert.deepEqual(second.module.snapshot(), first.module.snapshot());
  });
});
