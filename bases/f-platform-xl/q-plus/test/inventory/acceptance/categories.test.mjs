import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { newInventory } from '../inventory-harness.mjs';

const ERR = (error) => ({ ok: false, error });

describe('inventory.create_category', () => {
  it('creates a root category with a normalised name (doc example)', () => {
    const { call } = newInventory();
    const response = call('create_category', {
      org: 'acme', category_id: 'IT', name: '  Informatique  ', method: 'declining', useful_life_months: 60,
    }, '2026-01-05T09:00:00Z');
    assert.deepEqual(response, {
      ok: true,
      category: { category_id: 'IT', name: 'Informatique', parent_id: null, depth: 1, method: 'declining', useful_life_months: 60, item_count: 0 },
    });
  });

  it('applies defaults linear / 60 months', () => {
    const { call } = newInventory();
    const { category } = call('create_category', { org: 'o', category_id: 'C', name: 'C' });
    assert.equal(category.method, 'linear');
    assert.equal(category.useful_life_months, 60);
  });

  it('INVALID_ARGUMENT on shape and on an invalid method/life combination', () => {
    const { call } = newInventory();
    assert.deepEqual(call('create_category', { org: 'o', category_id: 'C' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_category', { org: 'o', category_id: 'C', name: 'x', extra: 1 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_category', { org: 'o', category_id: 'C', name: 'x', parent_id: null }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_category', { org: 'o', category_id: 'C', name: 'x', method: 'declining', useful_life_months: 30 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_category', { org: 'o', category_id: 'C', name: 'x', useful_life_months: 3.5 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('create_category', [1]), ERR('INVALID_ARGUMENT'));
    assert.equal(call('create_category', { org: 'o', category_id: 'C', name: 'x', method: 'declining' }).ok, true);
  });

  it('ALREADY_EXISTS on a duplicate identifier', () => {
    const { call } = newInventory();
    call('create_category', { org: 'o', category_id: 'C', name: 'x' });
    assert.deepEqual(call('create_category', { org: 'o', category_id: 'C', name: 'y' }), ERR('ALREADY_EXISTS'));
  });

  it('NOT_FOUND on an unknown parent', () => {
    const { call } = newInventory();
    assert.deepEqual(call('create_category', { org: 'o', category_id: 'C', name: 'x', parent_id: 'P' }), ERR('NOT_FOUND'));
  });

  it('FAILED_PRECONDITION under a depth-3 parent', () => {
    const { call } = newInventory();
    call('create_category', { org: 'o', category_id: 'A', name: 'a' });
    call('create_category', { org: 'o', category_id: 'B', name: 'b', parent_id: 'A' });
    const third = call('create_category', { org: 'o', category_id: 'C', name: 'c', parent_id: 'B' });
    assert.equal(third.category.depth, 3);
    assert.deepEqual(call('create_category', { org: 'o', category_id: 'D', name: 'd', parent_id: 'C' }), ERR('FAILED_PRECONDITION'));
  });

  it('CONFLICT on the same name key among siblings only', () => {
    const { call } = newInventory();
    call('create_category', { org: 'acme', category_id: 'IT', name: 'Informatique' });
    assert.deepEqual(call('create_category', { org: 'acme', category_id: 'X', name: 'informatique' }), ERR('CONFLICT'));
    assert.equal(call('create_category', { org: 'acme', category_id: 'X', name: 'informatique', parent_id: 'IT' }).ok, true);
    assert.equal(call('create_category', { org: 'other', category_id: 'IT', name: 'Informatique' }).ok, true);
  });
});

describe('inventory.list_categories', () => {
  it('lists in tree pre-order, siblings by name key then id', () => {
    const { call } = newInventory();
    call('create_category', { org: 'acme', category_id: 'FURN', name: 'Mobilier' });
    call('create_category', { org: 'acme', category_id: 'IT', name: 'Informatique' });
    call('create_category', { org: 'acme', category_id: 'IT-LAP2', name: 'Portables x', parent_id: 'IT' });
    call('create_category', { org: 'acme', category_id: 'IT-LAP', name: 'Portables', parent_id: 'IT' });
    const response = call('list_categories', { org: 'acme' });
    assert.deepEqual(response.categories.map((c) => c.category_id), ['IT', 'IT-LAP', 'IT-LAP2', 'FURN']);
  });

  it('gives an empty list for an unknown organisation, INVALID_ARGUMENT on bad org', () => {
    const { call } = newInventory();
    assert.deepEqual(call('list_categories', { org: 'nobody' }), { ok: true, categories: [] });
    assert.deepEqual(call('list_categories', { org: 'bad org' }), ERR('INVALID_ARGUMENT'));
  });

  it('counts the items of the direct category', () => {
    const { call } = newInventory();
    call('create_category', { org: 'o', category_id: 'A', name: 'a' });
    call('create_category', { org: 'o', category_id: 'B', name: 'b', parent_id: 'A' });
    call('create_item', { org: 'o', item_id: 'I', name: 'i', category_id: 'B', cost_cents: 1, in_service_date: '2025-01-01', location: 'L' });
    const counts = call('list_categories', { org: 'o' }).categories.map((c) => c.item_count);
    assert.deepEqual(counts, [0, 1]);
  });
});
