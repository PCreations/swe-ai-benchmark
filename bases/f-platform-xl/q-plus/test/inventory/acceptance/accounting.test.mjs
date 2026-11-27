import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { newInventory, seedAcme } from '../inventory-harness.mjs';

const ERR = (error) => ({ ok: false, error });

function seeded() {
  const harness = newInventory();
  seedAcme(harness);
  return harness;
}

describe('inventory.depreciation_schedule', () => {
  it('builds the declining schedule of EQ-1 (doc example)', () => {
    const { call } = seeded();
    const response = call('depreciation_schedule', { org: 'acme', item_id: 'EQ-1' });
    assert.equal(response.rate_bp, 3500);
    assert.equal(response.end_date, '2030-03-15');
    assert.deepEqual(response.rows.map((r) => r.allowance_cents), [420000, 273000, 177450, 164775, 164775]);
    assert.deepEqual(response.rows[1], { year: 2, start_date: '2026-03-15', months: 12, opening_cents: 780000, allowance_cents: 273000, closing_cents: 507000 });
  });

  it('builds a linear schedule with an incomplete last year, and none gives no rows', () => {
    const { call } = seeded();
    call('create_item', { org: 'acme', item_id: 'L', name: 'l', category_id: 'FURN', cost_cents: 1000, in_service_date: '2025-01-31', useful_life_months: 18, location: 'A' });
    const linear = call('depreciation_schedule', { org: 'acme', item_id: 'L' });
    assert.equal(linear.rate_bp, null);
    assert.deepEqual(linear.rows.map((r) => [r.months, r.allowance_cents]), [[12, 666], [6, 334]]);
    assert.equal(linear.rows[1].start_date, '2026-01-31');
    call('create_item', { org: 'acme', item_id: 'N', name: 'n', category_id: 'FURN', cost_cents: 1000, in_service_date: '2025-01-31', method: 'none', location: 'A' });
    assert.deepEqual(call('depreciation_schedule', { org: 'acme', item_id: 'N' }).rows, []);
  });

  it('reports INVALID_ARGUMENT and NOT_FOUND', () => {
    const { call } = seeded();
    assert.deepEqual(call('depreciation_schedule', { org: 'acme' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('depreciation_schedule', { org: 'acme', item_id: 'NOPE' }), ERR('NOT_FOUND'));
  });
});

describe('inventory.dispose_item', () => {
  it('retires EQ-2 with disposal movements in location order (doc example)', () => {
    const { call } = seeded();
    call('record_movement', { org: 'acme', item_id: 'EQ-1', kind: 'receipt', quantity: 1, location: 'DC1' });
    call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'transfer', quantity: 5, location: 'HQ', to_location: 'annex' });
    call('record_movement', { org: 'acme', item_id: 'EQ-2', kind: 'adjustment', quantity: 14, location: 'HQ' });
    call('schedule_maintenance', { org: 'acme', plan_id: 'MP-2', item_id: 'EQ-2', label: 'N', interval_days: 10 });
    const response = call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-10', proceeds_cents: 50000 }, '2026-01-14T08:00:00Z');
    assert.deepEqual(response, {
      ok: true, item_id: 'EQ-2', status: 'retired',
      disposal: { date: '2026-01-10', proceeds_cents: 50000, book_value_cents: 204000, gain_cents: -154000 },
      movements: ['MV-000006', 'MV-000007'],
    });
    const after = call('get_item', { org: 'acme', item_id: 'EQ-2', as_of: '2026-02-01' });
    assert.equal(after.item.quantity, 0);
    assert.deepEqual(after.valuation, { as_of: '2026-02-01', months_elapsed: 23, accumulated_cents: 46000, book_value_cents: 0 });
    assert.deepEqual(after.disposal, response.disposal);
    assert.equal(call('get_item', { org: 'acme', item_id: 'EQ-2', as_of: '2026-01-09' }).valuation.book_value_cents, 204000);
  });

  it('reports each documented error', () => {
    const { call } = seeded();
    assert.deepEqual(call('dispose_item', { org: 'acme', item_id: 'EQ-2' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('dispose_item', { org: 'acme', item_id: 'NOPE', disposal_date: '2026-01-01' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2024-01-30' }), ERR('OUT_OF_RANGE'));
    assert.deepEqual(call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-11' }), ERR('OUT_OF_RANGE'));
    call('start_maintenance', { org: 'acme', item_id: 'EQ-1' });
    assert.deepEqual(call('dispose_item', { org: 'acme', item_id: 'EQ-1', disposal_date: '2026-01-01' }), ERR('FAILED_PRECONDITION'));
    call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-01' });
    assert.deepEqual(call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-01' }), ERR('FAILED_PRECONDITION'));
  });
});

describe('inventory.valuation', () => {
  it('values counted items, groups by direct category, totals', () => {
    const { call } = seeded();
    call('create_category', { org: 'acme', category_id: 'IT-LAP', name: 'Portables', parent_id: 'IT' });
    call('create_item', { org: 'acme', item_id: 'EQ-3', name: 'p', category_id: 'IT-LAP', cost_cents: 1200, in_service_date: '2026-03-01', location: 'A' });
    const response = call('valuation', { org: 'acme', as_of: '2026-06-30' });
    assert.deepEqual(response.items.map((i) => i.item_id), ['EQ-1', 'EQ-2', 'EQ-3']);
    assert.deepEqual(response.items[0], { item_id: 'EQ-1', category_id: 'IT', cost_cents: 1200000, accumulated_cents: 488250, book_value_cents: 711750 });
    assert.deepEqual(response.by_category.map((c) => c.category_id), ['FURN', 'IT', 'IT-LAP']);
    assert.equal(response.totals.count, 3);
    const scoped = call('valuation', { org: 'acme', as_of: '2026-02-01', category_id: 'IT' });
    assert.deepEqual(scoped.items.map((i) => i.item_id), ['EQ-1']);
  });

  it('excludes items disposed by as_of and gives zeros when empty', () => {
    const { call } = seeded();
    call('dispose_item', { org: 'acme', item_id: 'EQ-2', disposal_date: '2026-01-05' });
    assert.deepEqual(call('valuation', { org: 'acme' }).items.map((i) => i.item_id), ['EQ-1']);
    assert.deepEqual(call('valuation', { org: 'acme', as_of: '2026-01-04' }).items.map((i) => i.item_id), ['EQ-1', 'EQ-2']);
    assert.deepEqual(call('valuation', { org: 'empty' }), {
      ok: true, as_of: '2026-01-10', items: [], by_category: [], totals: { count: 0, cost_cents: 0, accumulated_cents: 0, book_value_cents: 0 },
    });
  });

  it('reports INVALID_ARGUMENT and NOT_FOUND', () => {
    const { call } = seeded();
    assert.deepEqual(call('valuation', { org: 'acme', as_of: '2026-1-1' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('valuation', { org: 'acme', category_id: 'NOPE' }), ERR('NOT_FOUND'));
  });
});
