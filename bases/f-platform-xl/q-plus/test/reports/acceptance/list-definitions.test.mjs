import assert from 'node:assert/strict';
import { before, describe, it } from 'node:test';
import { createWorld } from '../helpers/acme-world.mjs';

const world = createWorld();
const list = (args) => world.call('reports.list_definitions', { org: 'acme', ...args });
const ids = (response) => response.definitions.map((definition) => definition.definition_id);

describe('reports.list_definitions (doc §6.2)', () => {
  before(() => {
    const schedule = { every: 'day', start: '2026-11-01T00:00:00Z' };
    world.must('reports.save_definition', { org: 'acme', definition_id: 'b', report: 'dashboard', params: { from_month: '@month', to_month: '@month' } });
    world.must('reports.save_definition', { org: 'acme', definition_id: 'a', report: 'dashboard', params: { from_month: '@month', to_month: '@month' }, schedule });
    world.must('reports.save_definition', { org: 'acme', definition_id: 'C', report: 'support_workload', params: {} });
  });

  it('sorts by identifier with code points', () => {
    assert.deepEqual(ids(list({})), ['C', 'a', 'b']);
  });

  it('filters by report and by schedule', () => {
    assert.deepEqual(ids(list({ report: 'dashboard' })), ['a', 'b']);
    assert.deepEqual(ids(list({ scheduled: true })), ['a']);
    assert.deepEqual(ids(list({ scheduled: false })), ['C', 'b']);
  });

  it('pages with an identifier cursor that need not exist', () => {
    const first = list({ limit: 2 });
    assert.deepEqual(ids(first), ['C', 'a']);
    assert.equal(first.next_cursor, 'a');
    const second = list({ limit: 2, cursor: first.next_cursor });
    assert.deepEqual(ids(second), ['b']);
    assert.equal(second.next_cursor, null);
    assert.deepEqual(ids(list({ cursor: 'D' })), ['a', 'b']);
    assert.equal(list({ report: 'dashboard', limit: 1, cursor: 'a' }).next_cursor, null);
  });

  it('reads an unknown organization as empty', () => {
    assert.deepEqual(world.call('reports.list_definitions', { org: 'other' }), { ok: true, definitions: [], next_cursor: null });
  });

  it('fails with INVALID_ARGUMENT', () => {
    for (const args of [{ limit: 0 }, { cursor: '' }, { report: 'x' }, { scheduled: null }, { extra: true }]) {
      assert.deepEqual(list(args), { ok: false, error: 'INVALID_ARGUMENT' }, JSON.stringify(args));
    }
  });
});
