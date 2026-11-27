import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createWorld } from '../helpers/acme-world.mjs';

const PARAMS = { from_month: '@month', to_month: '@month' };
const save = (world, args, at) => world.call('reports.save_definition', { org: 'acme', report: 'dashboard', params: PARAMS, ...args }, at);
const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };

describe('reports.save_definition (doc §6.1)', () => {
  it('refuses an existing definition without replace', () => {
    const world = createWorld();
    assert.equal(save(world, { definition_id: 'd1' }).ok, true);
    assert.deepEqual(save(world, { definition_id: 'd1' }), { ok: false, error: 'ALREADY_EXISTS' });
  });

  it('refuses a 51st definition', () => {
    const world = createWorld();
    for (let index = 0; index < 50; index += 1) assert.equal(save(world, { definition_id: `d${index}` }).ok, true);
    assert.deepEqual(save(world, { definition_id: 'd50' }), { ok: false, error: 'RESOURCE_EXHAUSTED' });
    assert.deepEqual(save(world, { definition_id: 'd7' }), { ok: false, error: 'ALREADY_EXISTS' });
    assert.equal(save(world, { definition_id: 'd7', replace: true }).definition.version, 2);
  });

  it('checks the shape before the existence', () => {
    const world = createWorld();
    assert.deepEqual(save(world, { definition_id: 'd1', params: {} }), INVALID);
    assert.equal(save(world, { definition_id: 'd1' }).ok, true);
    assert.deepEqual(save(world, { definition_id: 'd1', title: '' }), INVALID);
  });

  it('validates params against the report table without business checks', () => {
    const world = createWorld();
    assert.equal(save(world, { definition_id: 'long', params: { from_month: '2020-01', to_month: '2026-01' } }).ok, true);
    for (const params of [
      { ...PARAMS, org: 'acme' }, { ...PARAMS, format: 'csv' }, { ...PARAMS, limit: 1 }, { ...PARAMS, x: 1 },
      { from_month: '@week', to_month: '@month' }, [], 'params',
    ]) assert.deepEqual(save(world, { definition_id: 'x', params }), INVALID, JSON.stringify(params));
  });

  it('validates title, schedule, report and replace', () => {
    const world = createWorld();
    for (const extra of [
      { title: null }, { title: ' \t ' }, { title: 'a\u0001b' }, { title: 'x'.repeat(81) }, { title: 5 },
      { schedule: { every: 'year', start: '2026-01-01T00:00:00Z' } }, { schedule: { every: 'day' } },
      { schedule: { every: 'day', start: '2026-01-01T24:00:00Z' } }, { schedule: { every: 'day', start: '2026-01-01T00:00:00Z', x: 1 } },
      { schedule: [] }, { report: 'unknown' }, { replace: 'no' }, { definition_id: '-bad' },
    ]) assert.deepEqual(save(world, { definition_id: 'x', ...extra }), INVALID, JSON.stringify(extra));
  });

  it('accepts a null schedule and an 80 code point title', () => {
    const world = createWorld();
    const response = save(world, { definition_id: 'x', schedule: null, title: 'é'.repeat(80) });
    assert.equal(response.definition.schedule, null);
    assert.equal(response.definition.title, 'é'.repeat(80));
  });

  it('removes the schedule and the title on a replacement that omits them', () => {
    const world = createWorld();
    save(world, { definition_id: 'x', title: 'Titre', schedule: { every: 'day', start: '2026-11-15T12:00:00Z' } });
    const replaced = save(world, { definition_id: 'x', replace: true }, '2026-11-20T00:00:00Z');
    assert.equal(replaced.definition.schedule, null);
    assert.equal(replaced.definition.title, 'x');
  });

  it('starts next_run at start when the start is in the future, or at an occurrence equal to at', () => {
    const world = createWorld();
    const future = save(world, { definition_id: 'f', schedule: { every: 'day', start: '2027-01-01T00:00:00Z' } });
    assert.equal(future.definition.schedule.next_run, '2027-01-01T00:00:00Z');
    const exact = save(world, { definition_id: 'e', schedule: { every: 'day', start: '2026-11-10T12:00:00Z' } });
    assert.equal(exact.definition.schedule.next_run, '2026-11-15T12:00:00Z');
  });
});
