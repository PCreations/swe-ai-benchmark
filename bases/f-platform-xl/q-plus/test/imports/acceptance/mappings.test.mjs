import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { CATEGORY_MAPPING, ITEM_MAPPING, newImportsWorld, prepareCategoryImport } from '../imports-harness.mjs';

const ERR = (error) => ({ ok: false, error });

describe('imports.create_mapping', () => {
  it('creates the documented M-ITEM profile', () => {
    const { call } = newImportsWorld();
    const response = call('create_mapping', ITEM_MAPPING, '2026-02-01T10:01:00Z');
    assert.deepEqual(response, {
      ok: true,
      mapping: {
        mapping_id: 'M-ITEM', target: 'items', columns: ITEM_MAPPING.columns, defaults: [{ field: 'quantity', value: '1' }],
        decimal_separator: '.', date_format: 'dmy', created_at: '2026-02-01T10:01:00Z',
      },
    });
  });

  it('stores trimmed NFC sources and trimmed default values', () => {
    const { call } = newImportsWorld();
    const { mapping } = call('create_mapping', {
      org: 'o', mapping_id: 'M', target: 'movements',
      columns: [{ source: ' \tLibellé ', field: 'item_id' }, { source: '#2', field: 'kind' }],
      defaults: [{ field: 'quantity', value: ' 007 ' }, { field: 'location', value: 'HQ' }],
      decimal_separator: ',',
    });
    assert.equal(mapping.columns[0].source, 'Libellé');
    assert.deepEqual(mapping.defaults[0], { field: 'quantity', value: '007' });
    assert.equal(mapping.decimal_separator, ',');
  });

  it('INVALID_ARGUMENT on each malformed element', () => {
    const { call } = newImportsWorld();
    const base = { org: 'o', mapping_id: 'M', target: 'categories' };
    const cols = (...columns) => ({ ...base, columns });
    const ok = { source: 'a', field: 'category_id' };
    const cases = [
      cols(),
      cols({ source: 'a' }),
      cols({ source: 'a', field: 'category_id', extra: 1 }),
      cols({ source: 3, field: 'category_id' }),
      cols({ source: '   ', field: 'category_id' }),
      cols({ source: 'x'.repeat(65), field: 'category_id' }),
      cols({ source: '#0', field: 'category_id' }),
      cols({ source: '#01', field: 'category_id' }),
      cols({ source: '#1000', field: 'category_id' }),
      cols({ source: 'a', field: 'cost' }),
      cols(ok, { source: 'b', field: 'category_id' }),
      { ...cols(ok), defaults: [{ field: 'name', value: '   ' }] },
      { ...cols(ok), defaults: [{ field: 'useful_life_months', value: 'abc' }] },
      { ...cols(ok), defaults: [{ field: 'name', value: 'a' }, { field: 'name', value: 'b' }] },
      { ...cols(ok), defaults: [{ field: 'name', value: 1 }] },
      { ...cols(ok), defaults: [{ field: 'name' }] },
      { ...cols(ok), decimal_separator: ';' },
      { ...cols(ok), date_format: null },
      { ...cols(ok), target: 'people' },
      { ...cols(ok), unknown: true },
      { ...base, columns: Array.from({ length: 31 }, () => ok) },
    ];
    for (const args of cases) {
      assert.deepEqual(call('create_mapping', args), ERR('INVALID_ARGUMENT'), JSON.stringify(args));
    }
  });

  it('ALREADY_EXISTS, FAILED_PRECONDITION and RESOURCE_EXHAUSTED', () => {
    const { call } = newImportsWorld();
    call('create_mapping', CATEGORY_MAPPING);
    assert.deepEqual(call('create_mapping', CATEGORY_MAPPING), ERR('ALREADY_EXISTS'));
    assert.deepEqual(call('create_mapping', { org: 'acme', mapping_id: 'M-X', target: 'items', columns: [{ source: 'item_id', field: 'item_id' }] }), ERR('FAILED_PRECONDITION'));
    for (let index = 1; index < 50; index += 1) {
      assert.equal(call('create_mapping', { ...CATEGORY_MAPPING, mapping_id: `M${index}` }).ok, true);
    }
    assert.deepEqual(call('create_mapping', { ...CATEGORY_MAPPING, mapping_id: 'M50' }), ERR('RESOURCE_EXHAUSTED'));
  });
});

describe('imports.get_mapping / list_mappings / delete_mapping', () => {
  it('reads, lists by id with target filter, deletes', () => {
    const { call } = newImportsWorld();
    call('create_mapping', ITEM_MAPPING);
    call('create_mapping', CATEGORY_MAPPING);
    assert.equal(call('get_mapping', { org: 'acme', mapping_id: 'M-CAT' }).mapping.target, 'categories');
    assert.deepEqual(call('list_mappings', { org: 'acme' }).mappings.map((m) => m.mapping_id), ['M-CAT', 'M-ITEM']);
    assert.deepEqual(call('list_mappings', { org: 'acme', target: 'items' }).mappings.map((m) => m.mapping_id), ['M-ITEM']);
    assert.deepEqual(call('delete_mapping', { org: 'acme', mapping_id: 'M-ITEM' }), { ok: true, mapping_id: 'M-ITEM', deleted: true });
    assert.equal(call('create_mapping', ITEM_MAPPING).ok, true);
  });

  it('reports INVALID_ARGUMENT, NOT_FOUND and CONFLICT', () => {
    const world = newImportsWorld();
    const { call } = world;
    assert.deepEqual(call('get_mapping', { org: 'acme' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('get_mapping', { org: 'acme', mapping_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('list_mappings', { org: 'acme', target: 'x' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('delete_mapping', { org: 'acme', mapping_id: 'x y' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('delete_mapping', { org: 'acme', mapping_id: 'NOPE' }), ERR('NOT_FOUND'));
    prepareCategoryImport(world);
    call('validate', { org: 'acme', import_id: 'IMP-1', mapping_id: 'M-CAT' });
    assert.deepEqual(call('delete_mapping', { org: 'acme', mapping_id: 'M-CAT' }), ERR('CONFLICT'));
    call('cancel', { org: 'acme', import_id: 'IMP-1' });
    assert.equal(call('delete_mapping', { org: 'acme', mapping_id: 'M-CAT' }).ok, true);
    assert.equal(call('get_import', { org: 'acme', import_id: 'IMP-1' }).import.mapping_id, 'M-CAT');
  });
});
