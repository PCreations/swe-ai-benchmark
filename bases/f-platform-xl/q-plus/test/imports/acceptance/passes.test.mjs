import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { ITEM_CSV, ITEM_MAPPING, newImportsWorld, prepareCategoryImport } from '../imports-harness.mjs';

const ERR = (error) => ({ ok: false, error });
const CATEGORY_ERRORS = [
  { record: 4, line: 5, column: '#5', field: 'useful_life_months', code: 'invalid_integer', value: 'abc' },
  { record: 4, line: 5, column: 'Libellé', field: 'name', code: 'missing_value', value: null },
  { record: 5, line: 6, column: null, field: null, code: 'inventory:ALREADY_EXISTS', value: null },
];

describe('imports.validate', () => {
  it('dry-runs the category file without touching inventory (doc example)', () => {
    const world = newImportsWorld();
    prepareCategoryImport(world);
    const response = world.call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-CAT' });
    assert.deepEqual(response, {
      ok: true, import_id: 'IMP-1', status: 'validated', mapping_id: 'M-CAT', records: 5, valid: 3, invalid: 2, first_errors: CATEGORY_ERRORS,
    });
    assert.deepEqual(world.inv('list_categories', { org: 'acme' }).categories, []);
    const again = world.call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-CAT' });
    assert.deepEqual(again, response);
    assert.deepEqual(world.call('get_import', { org: 'acme', import_id: 'IMP-1' }).import.report, {
      kind: 'validate', mode: null, records: 5, valid: 3, invalid: 2, applied: 0, error_count: 3,
    });
  });

  it('reports each documented error in order', () => {
    const world = newImportsWorld();
    const { call } = world;
    prepareCategoryImport(world);
    call('create_mapping', ITEM_MAPPING);
    call('create_mapping', { org: 'acme', mapping_id: 'M-POS', target: 'categories', columns: [{ source: '#6', field: 'category_id' }, { source: '#2', field: 'name' }] });
    call('upload', { org: 'acme', import_id: 'NOHDR', target: 'categories', content: 'IT;x\n', has_header: false });
    call('upload', { org: 'acme', import_id: 'BROKEN', target: 'categories', content: '"' });
    assert.deepEqual(call('validate', { org: 'acme', import_id: 'IMP-1' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('validate', { org: 'acme', import_id: 'NOPE', mapping_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('validate', { org: 'acme', import_id: 'BROKEN', mapping_id: 'M-ITEM' }), ERR('FAILED_PRECONDITION'));
    assert.deepEqual(call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-ITEM' }), ERR('FAILED_PRECONDITION'));
    assert.deepEqual(call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-POS' }), ERR('FAILED_PRECONDITION'));
    assert.deepEqual(call('validate', { org: 'acme', import_id: 'NOHDR', mapping_id: 'M-CAT' }), ERR('FAILED_PRECONDITION'));
    assert.equal(call('get_import', { org: 'acme', import_id: 'IMP-1' }).import.status, 'uploaded');
  });
});

describe('imports.apply', () => {
  it('rejects atomically then applies partially (doc example)', () => {
    const world = newImportsWorld();
    prepareCategoryImport(world);
    const { call } = world;
    call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-CAT' });
    assert.deepEqual(call('apply', { org: 'acme', import_id: 'IMP-1' }), {
      ok: true, import_id: 'IMP-1', status: 'rejected', mode: 'atomic', records: 5, applied: 0, invalid: 2, first_errors: CATEGORY_ERRORS,
    });
    assert.deepEqual(world.inv('list_categories', { org: 'acme' }).categories, []);
    assert.deepEqual(call('apply', { org: 'acme', import_id: 'IMP-1' }), ERR('FAILED_PRECONDITION'));
    call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-CAT' });
    const partial = call('apply', { org: 'acme', import_id: 'IMP-1', mode: 'partial' });
    assert.equal(partial.status, 'applied');
    assert.equal(partial.applied, 3);
    assert.equal(partial.invalid, 2);
    const categories = world.inv('list_categories', { org: 'acme' }).categories;
    assert.deepEqual(categories.map((c) => [c.category_id, c.name, c.parent_id]), [
      ['IT', 'Informatique', null], ['IT-LAP', 'Portables; légers', 'IT'], ['FURN', 'Mobilier', null],
    ]);
    assert.deepEqual(call('apply', { org: 'acme', import_id: 'IMP-1' }), ERR('FAILED_PRECONDITION'));
  });

  it('applies the documented item file partially', () => {
    const world = newImportsWorld();
    const { call, inv } = world;
    inv('create_category', { org: 'acme', category_id: 'IT', name: 'Informatique' });
    inv('create_category', { org: 'acme', category_id: 'IT-LAP', name: 'Portables', parent_id: 'IT' });
    inv('create_category', { org: 'acme', category_id: 'FURN', name: 'Mobilier' });
    call('create_mapping', ITEM_MAPPING);
    call('upload', { org: 'acme', import_id: 'IMP-2', target: 'items', content: ITEM_CSV });
    const validated = call('validate', { org: 'acme', import_id: 'IMP-2', mapping_id: 'M-ITEM' });
    assert.deepEqual([validated.records, validated.valid, validated.invalid], [6, 2, 4]);
    assert.deepEqual(validated.first_errors.map((e) => [e.record, e.code, e.column, e.value]), [
      [3, 'inventory:NOT_FOUND', null, null],
      [4, 'invalid_money', 'cost', '99.999'],
      [4, 'invalid_date', 'acquired', '32/01/2026'],
      [5, 'inventory:CONFLICT', null, null],
      [6, 'column_count', null, '2'],
    ]);
    call('apply', { org: 'acme', import_id: 'IMP-2', mode: 'partial' }, '2026-02-02T09:00:00Z');
    const items = inv('list_items', { org: 'acme' }).items;
    assert.deepEqual(items.map((i) => [i.item_id, i.name, i.cost_cents, i.quantity]), [
      ['EQ-1', 'Serveur', 1200000, 1], ['EQ-2', 'Chaise "confort"', 250050, 20],
    ]);
    assert.equal(inv('get_item', { org: 'acme', item_id: 'EQ-1' }).item.created_at, '2026-02-02T09:00:00Z');
  });

  it('applies atomically a clean movement file with consecutive numbers', () => {
    const world = newImportsWorld();
    const { call, inv } = world;
    inv('create_category', { org: 'acme', category_id: 'C', name: 'c' });
    inv('create_item', { org: 'acme', item_id: 'I', name: 'i', category_id: 'C', cost_cents: 1, in_service_date: '2025-01-01', location: 'HQ', quantity: 0 });
    call('create_mapping', {
      org: 'acme', mapping_id: 'MV', target: 'movements',
      columns: [{ source: '#1', field: 'kind' }, { source: '#2', field: 'quantity' }, { source: '#3', field: 'to_location' }, { source: '#4', field: 'note' }],
      defaults: [{ field: 'item_id', value: 'I' }, { field: 'location', value: 'hq' }],
    });
    call('upload', { org: 'acme', import_id: 'M1', target: 'movements', has_header: false, content: 'RECEIPT,10,,arrivée\nissue,4,,\nTransfer,2,annex,\n' });
    assert.equal(call('validate', { org: 'acme', import_id: 'M1', mapping_id: 'MV' }).invalid, 0);
    const applied = call('apply', { org: 'acme', import_id: 'M1' }, '2026-03-01T00:00:00Z');
    assert.deepEqual([applied.status, applied.mode, applied.applied, applied.first_errors], ['applied', 'atomic', 3, []]);
    const movements = inv('list_movements', { org: 'acme' }).movements;
    assert.deepEqual(movements.map((m) => [m.movement_id, m.kind, m.at]), [
      ['MV-000001', 'receipt', '2026-03-01T00:00:00Z'], ['MV-000002', 'issue', '2026-03-01T00:00:00Z'], ['MV-000003', 'transfer', '2026-03-01T00:00:00Z'],
    ]);
    assert.equal(movements[0].note, 'arrivée');
  });

  it('reports INVALID_ARGUMENT, NOT_FOUND and FAILED_PRECONDITION', () => {
    const world = newImportsWorld();
    prepareCategoryImport(world);
    assert.deepEqual(world.call('apply', { org: 'acme', import_id: 'IMP-1', mode: 'all' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(world.call('apply', { org: 'acme', import_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(world.call('apply', { org: 'acme', import_id: 'IMP-1' }), ERR('FAILED_PRECONDITION'));
  });
});

describe('imports.errors / imports.cancel', () => {
  it('pages the last report as JSON and CSV (doc example)', () => {
    const world = newImportsWorld();
    prepareCategoryImport(world);
    const { call } = world;
    call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-CAT' });
    call('apply', { org: 'acme', import_id: 'IMP-1' });
    assert.deepEqual(call('errors', { org: 'acme', import_id: 'IMP-1', format: 'csv' }), {
      ok: true, import_id: 'IMP-1', kind: 'apply', total: 3, offset: 0, next_offset: null,
      csv: 'record,line,column,field,code,value\r\n4,5,#5,useful_life_months,invalid_integer,abc\r\n4,5,Libellé,name,missing_value,\r\n5,6,,,inventory:ALREADY_EXISTS,\r\n',
    });
    const page = call('errors', { org: 'acme', import_id: 'IMP-1', offset: 1, limit: 1 });
    assert.deepEqual(page, { ok: true, import_id: 'IMP-1', kind: 'apply', total: 3, offset: 1, next_offset: 2, errors: [CATEGORY_ERRORS[1]] });
    assert.deepEqual(call('errors', { org: 'acme', import_id: 'IMP-1', offset: 9, format: 'csv' }).csv, 'record,line,column,field,code,value\r\n');
  });

  it('errors reports INVALID_ARGUMENT, NOT_FOUND and FAILED_PRECONDITION', () => {
    const world = newImportsWorld();
    prepareCategoryImport(world);
    assert.deepEqual(world.call('errors', { org: 'acme', import_id: 'IMP-1', format: 'xml' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(world.call('errors', { org: 'acme', import_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(world.call('errors', { org: 'acme', import_id: 'IMP-1' }), ERR('FAILED_PRECONDITION'));
  });

  it('cancels non-final imports only', () => {
    const world = newImportsWorld();
    prepareCategoryImport(world);
    const { call } = world;
    assert.deepEqual(call('cancel', { org: 'acme', import_id: 'IMP-1' }), { ok: true, import_id: 'IMP-1', status: 'cancelled' });
    assert.deepEqual(call('cancel', { org: 'acme', import_id: 'IMP-1' }), ERR('FAILED_PRECONDITION'));
    assert.deepEqual(call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-CAT' }), ERR('FAILED_PRECONDITION'));
    assert.equal(call('preview', { org: 'acme', import_id: 'IMP-1' }).rows.length, 5);
    assert.deepEqual(call('cancel', { org: 'acme' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('cancel', { org: 'acme', import_id: 'NOPE' }), ERR('NOT_FOUND'));
  });
});
