import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { newInventory, seedAcme } from '../inventory-harness.mjs';

const ERR = (error) => ({ ok: false, error });
const BASE_ITEM = { org: 'acme', item_id: 'EQ-9', name: 'x', category_id: 'IT', cost_cents: 100, in_service_date: '2025-01-01', location: 'L' };

describe('inventory.create_item', () => {
  it('creates the documented item and its initial movement', () => {
    const harness = newInventory();
    seedAcme(harness);
    const { item } = harness.call('get_item', { org: 'acme', item_id: 'EQ-1' });
    assert.deepEqual(item, {
      item_id: 'EQ-1', name: 'Serveur R740', category_id: 'IT', serial: 'SN-001', status: 'active',
      cost_cents: 1200000, salvage_cents: 0, in_service_date: '2025-03-15', method: 'declining', useful_life_months: 60,
      quantity: 1, stock: [{ location: 'DC1', quantity: 1 }], maintenance_cost_cents: 0, created_at: '2026-01-10T10:00:00Z',
    });
    const { movements } = harness.call('list_movements', { org: 'acme', item_id: 'EQ-1' });
    assert.deepEqual(movements[0], {
      movement_id: 'MV-000001', item_id: 'EQ-1', kind: 'initial', location: 'DC1', to_location: null,
      quantity: 1, delta: 1, at: '2026-01-10T10:00:00Z', note: null,
    });
  });

  it('creates no movement for a zero quantity', () => {
    const harness = newInventory();
    seedAcme(harness);
    const { item } = harness.call('create_item', { ...BASE_ITEM, quantity: 0 });
    assert.equal(item.quantity, 0);
    assert.deepEqual(item.stock, []);
    assert.equal(harness.call('list_movements', { org: 'acme', item_id: 'EQ-9' }).movements.length, 0);
  });

  it('INVALID_ARGUMENT on shape, salvage above cost and invalid explicit policy', () => {
    const harness = newInventory();
    seedAcme(harness);
    const { call } = harness;
    assert.deepEqual(call('create_item', { ...BASE_ITEM, location: undefined }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_item', { ...BASE_ITEM, salvage_cents: 101 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_item', { ...BASE_ITEM, method: 'declining', useful_life_months: 30 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_item', { ...BASE_ITEM, in_service_date: '2026-02-29' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_item', { ...BASE_ITEM, serial: 'bad serial' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_item', { ...BASE_ITEM, cost_cents: '100' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_item', { ...BASE_ITEM, name: 'a\u0001b' }), ERR('INVALID_ARGUMENT'));
  });

  it('ALREADY_EXISTS, NOT_FOUND, CONFLICT, FAILED_PRECONDITION in that order', () => {
    const harness = newInventory();
    seedAcme(harness);
    const { call } = harness;
    assert.deepEqual(call('create_item', { ...BASE_ITEM, item_id: 'EQ-1', category_id: 'NOPE' }), ERR('ALREADY_EXISTS'));
    assert.deepEqual(call('create_item', { ...BASE_ITEM, category_id: 'NOPE', serial: 'SN-001' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('create_item', { ...BASE_ITEM, serial: 'sn-001' }), ERR('CONFLICT'));
    call('create_category', { org: 'acme', category_id: 'SHORT', name: 'Short', useful_life_months: 30 });
    assert.deepEqual(call('create_item', { ...BASE_ITEM, category_id: 'SHORT', method: 'declining' }), ERR('FAILED_PRECONDITION'));
  });

  it('a failure consumes no movement number', () => {
    const harness = newInventory();
    seedAcme(harness);
    harness.call('create_item', { ...BASE_ITEM, serial: 'SN-001' });
    const { item } = harness.call('create_item', { ...BASE_ITEM, item_id: 'EQ-10' });
    assert.equal(item.quantity, 1);
    const last = harness.call('list_movements', { org: 'acme' }).movements.at(-1);
    assert.equal(last.movement_id, 'MV-000003');
  });
});

describe('inventory.get_item', () => {
  it('values the item at as_of (doc example)', () => {
    const harness = newInventory();
    seedAcme(harness);
    const response = harness.call('get_item', { org: 'acme', item_id: 'EQ-1', as_of: '2026-06-30' });
    assert.deepEqual(response.valuation, { as_of: '2026-06-30', months_elapsed: 15, accumulated_cents: 488250, book_value_cents: 711750 });
    assert.equal(response.maintenance, null);
    assert.equal(response.disposal, null);
  });

  it('defaults as_of to today and reports NOT_FOUND / INVALID_ARGUMENT', () => {
    const harness = newInventory();
    seedAcme(harness);
    const response = harness.call('get_item', { org: 'acme', item_id: 'EQ-1' }, '2025-03-14T00:00:00Z');
    assert.deepEqual(response.valuation, { as_of: '2025-03-14', months_elapsed: 0, accumulated_cents: 0, book_value_cents: 1200000 });
    assert.deepEqual(harness.call('get_item', { org: 'acme', item_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(harness.call('get_item', { org: 'acme', item_id: 'EQ-1', as_of: '1999-12-31' }), ERR('INVALID_ARGUMENT'));
  });
});

describe('inventory.update_item', () => {
  it('replaces the given fields and keeps the policy', () => {
    const harness = newInventory();
    seedAcme(harness);
    const { item } = harness.call('update_item', { org: 'acme', item_id: 'EQ-1', name: ' Srv ', category_id: 'FURN', serial: null });
    assert.equal(item.name, 'Srv');
    assert.equal(item.category_id, 'FURN');
    assert.equal(item.serial, null);
    assert.equal(item.method, 'declining');
  });

  it('accepts re-giving its own serial', () => {
    const harness = newInventory();
    seedAcme(harness);
    assert.equal(harness.call('update_item', { org: 'acme', item_id: 'EQ-1', serial: 'sn-001' }).item.serial, 'sn-001');
  });

  it('reports each documented error', () => {
    const harness = newInventory();
    seedAcme(harness);
    const { call } = harness;
    assert.deepEqual(call('update_item', { org: 'acme', item_id: 'EQ-1' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('update_item', { org: 'acme', item_id: 'EQ-1', name: null }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('update_item', { org: 'acme', item_id: 'NOPE', name: 'x' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('update_item', { org: 'acme', item_id: 'EQ-1', category_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('update_item', { org: 'acme', item_id: 'EQ-2', serial: 'SN-001' }), ERR('CONFLICT'));
    call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-10' });
    assert.deepEqual(call('update_item', { org: 'acme', item_id: 'EQ-2', serial: 'SN-001' }), ERR('FAILED_PRECONDITION'));
  });
});

describe('inventory.list_items', () => {
  it('filters by category subtree, status and location, paginates by item_id', () => {
    const harness = newInventory();
    seedAcme(harness);
    const { call } = harness;
    call('create_category', { org: 'acme', category_id: 'IT-LAP', name: 'Portables', parent_id: 'IT' });
    call('create_item', { ...BASE_ITEM, item_id: 'EQ-3', category_id: 'IT-LAP', location: 'hq' });
    assert.deepEqual(call('list_items', { org: 'acme', category_id: 'IT' }).items.map((i) => i.item_id), ['EQ-1', 'EQ-3']);
    assert.deepEqual(call('list_items', { org: 'acme', location: 'hq' }).items.map((i) => i.item_id), ['EQ-2', 'EQ-3']);
    assert.deepEqual(call('list_items', { org: 'acme', status: 'retired' }).items, []);
    const first = call('list_items', { org: 'acme', limit: 2 });
    assert.equal(first.next_cursor, 'EQ-2');
    assert.deepEqual(first.items[0], { item_id: 'EQ-1', name: 'Serveur R740', category_id: 'IT', status: 'active', quantity: 1, cost_cents: 1200000 });
    const second = call('list_items', { org: 'acme', limit: 2, cursor: first.next_cursor });
    assert.deepEqual(second.items.map((i) => i.item_id), ['EQ-3']);
    assert.equal(second.next_cursor, null);
    assert.deepEqual(call('list_items', { org: 'acme', cursor: 'EQ-1x' }).items.map((i) => i.item_id), ['EQ-2', 'EQ-3']);
  });

  it('reports INVALID_ARGUMENT and NOT_FOUND', () => {
    const { call } = newInventory();
    assert.deepEqual(call('list_items', { org: 'o', limit: 101 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('list_items', { org: 'o', category_id: 'C' }), ERR('NOT_FOUND'));
  });
});
