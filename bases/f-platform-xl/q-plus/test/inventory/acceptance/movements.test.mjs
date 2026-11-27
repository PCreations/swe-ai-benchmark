import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { newInventory, seedAcme } from '../inventory-harness.mjs';

const ERR = (error) => ({ ok: false, error });

/** Seeds acme so that it has exactly three movements before the doc example. */
function seededWithThreeMovements() {
  const harness = newInventory();
  seedAcme(harness);
  harness.call('record_movement', { org: 'acme', item_id: 'EQ-1', kind: 'receipt', quantity: 1, location: 'DC1' });
  return harness;
}

describe('inventory.record_movement', () => {
  it('transfers, refuses an excessive issue, then adjusts (doc example)', () => {
    const { call } = seededWithThreeMovements();
    const transfer = call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'transfer', quantity: 5, location: 'HQ', to_location: 'annex' }, '2026-01-11T08:00:00Z');
    assert.deepEqual(transfer, {
      ok: true,
      movement: { movement_id: 'MV-000004', item_id: 'EQ-2', kind: 'transfer', location: 'HQ', to_location: 'ANNEX', quantity: 5, delta: 0, at: '2026-01-11T08:00:00Z', note: null },
      quantity: 20,
      stock: [{ location: 'ANNEX', quantity: 5 }, { location: 'HQ', quantity: 15 }],
    });
    assert.deepEqual(call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'issue', quantity: 16, location: 'HQ' }), ERR('OUT_OF_RANGE'));
    const adjustment = call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'adjustment', quantity: 14, location: 'hq', note: 'inventaire\tannuel' });
    assert.equal(adjustment.movement.movement_id, 'MV-000005');
    assert.equal(adjustment.movement.delta, -1);
    assert.equal(adjustment.movement.note, 'inventaire annuel');
    assert.equal(adjustment.quantity, 19);
  });

  it('records receipts, issues and zero-delta adjustments; empties a location', () => {
    const { call } = seededWithThreeMovements();
    assert.equal(call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'issue', quantity: 20, location: 'HQ' }).quantity, 0);
    const receipt = call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'receipt', quantity: 3, location: 'x' });
    assert.deepEqual(receipt.stock, [{ location: 'X', quantity: 3 }]);
    const same = call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'adjustment', quantity: 3, location: 'X' });
    assert.equal(same.movement.delta, 0);
    const zero = call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'adjustment', quantity: 0, location: 'X' });
    assert.deepEqual(zero.stock, []);
  });

  it('INVALID_ARGUMENT on shape and destination rules', () => {
    const { call } = seededWithThreeMovements();
    const base = { org: 'acme', item_id: 'EQ-2', quantity: 1, location: 'HQ' };
    assert.deepEqual(call('record_movement', { ...base, kind: 'transfer' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('record_movement', { ...base, kind: 'receipt', to_location: 'B' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('record_movement', { ...base, kind: 'transfer', to_location: 'hq' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('record_movement', { ...base, kind: 'receipt', quantity: 0 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('record_movement', { ...base, kind: 'initial' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('record_movement', { ...base, kind: 'receipt', location: 'ABCDEFGHIJKLMNOPQ' }), ERR('INVALID_ARGUMENT'));
  });

  it('NOT_FOUND, FAILED_PRECONDITION and OUT_OF_RANGE', () => {
    const { call } = seededWithThreeMovements();
    assert.deepEqual(call('record_movement', { org: 'acme', item_id: 'NOPE', kind: 'receipt', quantity: 1, location: 'A' }), ERR('NOT_FOUND'));
    call('start_maintenance', { org: 'acme', item_id: 'EQ-1' });
    assert.deepEqual(call('record_movement', { org: 'acme', item_id: 'EQ-1', kind: 'issue', quantity: 1, location: 'DC1' }), ERR('FAILED_PRECONDITION'));
    assert.equal(call('record_movement', { org: 'acme', item_id: 'EQ-1', kind: 'receipt', quantity: 1, location: 'DC1' }).ok, true);
    assert.deepEqual(call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'receipt', quantity: 999981, location: 'HQ' }), ERR('OUT_OF_RANGE'));
    assert.deepEqual(call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'adjustment', quantity: 1000000, location: 'B' }), ERR('OUT_OF_RANGE'));
    assert.deepEqual(call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'transfer', quantity: 1, location: 'B', to_location: 'C' }), ERR('OUT_OF_RANGE'));
    call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-10' });
    assert.deepEqual(call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'receipt', quantity: 1, location: 'HQ' }), ERR('FAILED_PRECONDITION'));
  });
});

describe('inventory.list_movements', () => {
  it('filters by item, kind, location and period; paginates numerically', () => {
    const { call } = seededWithThreeMovements();
    call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'transfer', quantity: 5, location: 'HQ', to_location: 'annex' }, '2026-01-11T08:00:00Z');
    assert.deepEqual(call('list_movements', { org: 'acme', location: 'annex' }).movements.map((m) => m.movement_id), ['MV-000004']);
    assert.deepEqual(call('list_movements', { org: 'acme', kind: 'initial' }).movements.length, 2);
    const period = call('list_movements', { org: 'acme', from: '2026-01-11T00:00:00Z', to: '2026-01-12T00:00:00Z' });
    assert.deepEqual(period.movements.map((m) => m.movement_id), ['MV-000004']);
    assert.deepEqual(call('list_movements', { org: 'acme', from: '2026-01-11T00:00:00Z', to: '2026-01-11T00:00:00Z' }).movements, []);
    const page = call('list_movements', { org: 'acme', limit: 2 });
    assert.equal(page.next_cursor, 'MV-000002');
    const rest = call('list_movements', { org: 'acme', cursor: 'MV-0000002' });
    assert.deepEqual(rest.movements.map((m) => m.movement_id), ['MV-000003', 'MV-000004']);
    assert.equal(rest.next_cursor, null);
  });

  it('reports INVALID_ARGUMENT and NOT_FOUND', () => {
    const { call } = seededWithThreeMovements();
    assert.deepEqual(call('list_movements', { org: 'acme', from: '2026-01-12T00:00:00Z', to: '2026-01-11T00:00:00Z' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('list_movements', { org: 'acme', cursor: 'MV-12' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('list_movements', { org: 'acme', limit: 0 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('list_movements', { org: 'acme', from: '2026-13-01T00:00:00Z' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('list_movements', { org: 'acme', item_id: 'NOPE' }), ERR('NOT_FOUND'));
  });
});
