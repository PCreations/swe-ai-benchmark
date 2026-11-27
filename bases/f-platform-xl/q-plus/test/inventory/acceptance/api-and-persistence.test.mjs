import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { newInventory, reloadInventory, seedAcme } from '../inventory-harness.mjs';

describe('inventory api — writes (doc §9.1)', () => {
  it('createCategory / createItem / recordMovement behave like the operations', () => {
    const harness = newInventory();
    const { api } = harness.module;
    const at = '2026-02-01T10:00:00Z';
    assert.equal(api.createCategory({ org: 'o', category_id: 'C', name: 'c' }, at).ok, true);
    assert.deepEqual(api.createCategory({ org: 'o', category_id: 'C', name: 'c' }, at), { ok: false, error: 'ALREADY_EXISTS' });
    const created = api.createItem({ org: 'o', item_id: 'I', name: 'i', category_id: 'C', cost_cents: 5, in_service_date: '2025-01-01', location: 'a' }, at);
    assert.equal(created.item.created_at, at);
    const moved = api.recordMovement({ org: 'o', item_id: 'I', kind: 'receipt', quantity: 2, location: 'A' }, at);
    assert.equal(moved.movement.at, at);
    assert.equal(moved.quantity, 3);
    assert.ok(harness.dirty() >= 3);
  });

  it('dryRun restores the exact state, counters included, and returns fn result', () => {
    const harness = newInventory();
    seedAcme(harness);
    const { api } = harness.module;
    const before = JSON.stringify(harness.module.snapshot());
    const dirtyBefore = harness.dirty();
    const result = api.dryRun(() => {
      const first = api.createCategory({ org: 'acme', category_id: 'NEW', name: 'New' }, '2026-02-01T00:00:00Z');
      const second = api.createItem({ org: 'acme', item_id: 'X', name: 'x', category_id: 'NEW', cost_cents: 1, in_service_date: '2025-01-01', location: 'A' }, '2026-02-01T00:00:00Z');
      return [first.ok, second.ok, api.listCategories('acme').length];
    });
    assert.deepEqual(result, [true, true, 3]);
    assert.equal(JSON.stringify(harness.module.snapshot()), before);
    assert.equal(harness.dirty(), dirtyBefore);
    const next = api.recordMovement({ org: 'acme', item_id: 'EQ-1', kind: 'receipt', quantity: 1, location: 'A' }, '2026-02-01T00:00:00Z');
    assert.equal(next.movement.movement_id, 'MV-000003');
  });

  it('dryRun restores the state even when fn throws', () => {
    const harness = newInventory();
    const { api } = harness.module;
    assert.throws(() => api.dryRun(() => {
      api.createCategory({ org: 'o', category_id: 'C', name: 'c' }, '2026-02-01T00:00:00Z');
      throw new Error('boom');
    }), /boom/);
    assert.deepEqual(api.listCategories('o'), []);
  });
});

describe('inventory api — reads (doc §9.2)', () => {
  it('listCategories, itemValues, listMovements and getItem', () => {
    const harness = newInventory();
    seedAcme(harness);
    const { api } = harness.module;
    assert.deepEqual(api.listCategories('acme').map((c) => c.category_id), ['IT', 'FURN']);
    const values = api.itemValues('acme', '2026-06-30');
    assert.deepEqual(values[0], {
      item_id: 'EQ-1', name: 'Serveur R740', category_id: 'IT', in_service_date: '2025-03-15', method: 'declining',
      cost_cents: 1200000, accumulated_cents: 488250, book_value_cents: 711750,
    });
    assert.deepEqual(api.itemValues('acme', '2026-06-30', 'FURN').map((v) => v.item_id), ['EQ-2']);
    assert.deepEqual(api.itemValues('acme', '2024-01-30'), []);
    assert.deepEqual(api.listMovements('acme', { location: 'HQ' }).map((m) => m.movement_id), ['MV-000002']);
    assert.deepEqual(api.listMovements('acme', {}).length, 2);
    assert.deepEqual(api.listMovements('acme').length, 2);
    assert.deepEqual(api.listMovements('acme', { kind: 'initial', item_id: 'EQ-1', from: '2026-01-01T00:00:00Z', to: '2027-01-01T00:00:00Z' }).length, 1);
    assert.deepEqual(api.listMovements('nobody', {}), []);
    const item = api.getItem('acme', 'EQ-1', '2026-06-30');
    assert.equal(item.valuation.book_value_cents, 711750);
    assert.equal(item.quantity, 1);
    assert.equal(api.getItem('acme', 'NOPE', '2026-06-30'), null);
  });
});

describe('inventory persistence (doc §8)', () => {
  it('a reloaded module answers exactly as the original', () => {
    const original = newInventory();
    seedAcme(original);
    original.call('schedule_maintenance', { org: 'acme', plan_id: 'MP-1', item_id: 'EQ-1', label: 'R', interval_days: 30 });
    original.call('start_maintenance', { org: 'acme', item_id: 'EQ-1', plan_id: 'MP-1' });
    original.call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-10' });
    original.call('create_category', { org: '__proto__', category_id: 'constructor', name: 'Proto' });
    const reloaded = reloadInventory(original);
    for (const [verb, args] of [
      ['get_item', { org: 'acme', item_id: 'EQ-1' }],
      ['get_item', { org: 'acme', item_id: 'EQ-2' }],
      ['list_movements', { org: 'acme' }],
      ['list_categories', { org: '__proto__' }],
      ['list_due_maintenance', { org: 'acme', horizon_days: 60 }],
    ]) {
      assert.deepEqual(reloaded.call(verb, args), original.call(verb, args));
    }
    const fromReloaded = reloaded.call('record_movement', { org: 'acme', item_id: 'EQ-1', kind: 'receipt', quantity: 1, location: 'A' });
    const fromOriginal = original.call('record_movement', { org: 'acme', item_id: 'EQ-1', kind: 'receipt', quantity: 1, location: 'A' });
    assert.deepEqual(fromReloaded, fromOriginal);
  });
});
