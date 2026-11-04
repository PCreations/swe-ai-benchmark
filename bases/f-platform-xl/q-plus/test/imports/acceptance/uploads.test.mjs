import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { CATEGORY_CSV, newImportsWorld, prepareCategoryImport } from '../imports-harness.mjs';

const ERR = (error) => ({ ok: false, error });
const upload = (call, importId, content, extra = {}) => call('upload', { org: 'acme', import_id: importId, target: 'categories', content, ...extra }, '2026-02-01T10:04:00Z');

describe('imports.upload', () => {
  it('reads the documented category file', () => {
    const { call } = newImportsWorld();
    assert.deepEqual(upload(call, 'IMP-1', CATEGORY_CSV), {
      ok: true,
      import: {
        import_id: 'IMP-1', target: 'categories', status: 'uploaded', delimiter: ';', has_header: true,
        columns: ['code', 'libellé', 'parent', 'méthode', 'durée'], column_count: 5, records: 5,
        created_at: '2026-02-01T10:04:00Z', mapping_id: null, report: null, parse_error: null,
      },
    });
  });

  it('stores read errors as failed imports (documented contents)', () => {
    const { call } = newImportsWorld();
    const cases = [
      ['a,b\n1,"x"y\n', { reason: 'invalid_quote', line: 2 }],
      ['a,A\n1,2\n', { reason: 'duplicate_header', line: 1 }],
      ['a,b\n1,"open\n', { reason: 'unterminated_quote', line: 2 }],
      ['\r\n\r\n', { reason: 'empty_file', line: 1 }],
      ['a, \n1,2\n', { reason: 'empty_header', line: 1 }],
      ['a,b"c\n', { reason: 'invalid_quote', line: 1 }],
    ];
    cases.forEach(([content, parseError], index) => {
      const { import: view } = upload(call, `F${index}`, content);
      assert.equal(view.status, 'failed');
      assert.deepEqual(view.parse_error, parseError);
      assert.equal(view.columns, null);
      assert.equal(view.column_count, 0);
      assert.equal(view.records, 0);
    });
  });

  it('honours delimiter and has_header', () => {
    const { call } = newImportsWorld();
    const tabbed = upload(call, 'T', 'a\tb;c\n1\t2;3', { delimiter: '\t', has_header: false });
    assert.equal(tabbed.import.delimiter, '\t');
    assert.equal(tabbed.import.columns, null);
    assert.equal(tabbed.import.column_count, 2);
    assert.equal(tabbed.import.records, 2);
  });

  it('INVALID_ARGUMENT, ALREADY_EXISTS and RESOURCE_EXHAUSTED', () => {
    const { call } = newImportsWorld();
    assert.deepEqual(upload(call, 'X', 42), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(upload(call, 'X', 'a', { delimiter: '|' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(upload(call, 'X', 'a', { has_header: 'yes' }), ERR('INVALID_ARGUMENT'));
    upload(call, 'X', 'a\n1');
    assert.deepEqual(upload(call, 'X', 'a\n1'), ERR('ALREADY_EXISTS'));
    assert.deepEqual(upload(call, 'BIG', 'x'.repeat(200001)), ERR('RESOURCE_EXHAUSTED'));
    assert.equal(upload(call, 'MAX', 'x'.repeat(200000)).ok, true);
    assert.deepEqual(upload(call, 'MANY', `h\n${'1\n'.repeat(5001)}`), ERR('RESOURCE_EXHAUSTED'));
    assert.equal(upload(call, 'FIVE-K', `h\n${'1\n'.repeat(5000)}`).import.records, 5000);
    assert.deepEqual(upload(call, 'MANY', `h\n${'1\n'.repeat(5001)}`), ERR('RESOURCE_EXHAUSTED'));
  });
});

describe('imports.get_import / list_imports', () => {
  it('reads one import and paginates by id with filters', () => {
    const { call } = newImportsWorld();
    upload(call, 'B', 'a\n1');
    upload(call, 'A', 'a,"');
    call('upload', { org: 'acme', import_id: 'C', target: 'items', content: 'a\n1' });
    assert.equal(call('get_import', { org: 'acme', import_id: 'A' }).import.status, 'failed');
    const first = call('list_imports', { org: 'acme', limit: 2 });
    assert.deepEqual(first.imports.map((i) => i.import_id), ['A', 'B']);
    assert.equal(first.next_cursor, 'B');
    assert.deepEqual(first.imports[1], { import_id: 'B', target: 'categories', status: 'uploaded', records: 1, created_at: '2026-02-01T10:04:00Z' });
    const second = call('list_imports', { org: 'acme', limit: 2, cursor: 'B' });
    assert.deepEqual(second, { ok: true, imports: [{ import_id: 'C', target: 'items', status: 'uploaded', records: 1, created_at: '2026-02-01T10:00:00Z' }], next_cursor: null });
    assert.deepEqual(call('list_imports', { org: 'acme', status: 'failed' }).imports.map((i) => i.import_id), ['A']);
    assert.deepEqual(call('list_imports', { org: 'acme', target: 'items' }).imports.map((i) => i.import_id), ['C']);
  });

  it('reports INVALID_ARGUMENT and NOT_FOUND', () => {
    const { call } = newImportsWorld();
    assert.deepEqual(call('get_import', { org: 'acme', import_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('get_import', { org: 'acme', import_id: '' }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('list_imports', { org: 'acme', limit: 0 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('list_imports', { org: 'acme', status: 'done' }), ERR('INVALID_ARGUMENT'));
  });
});

describe('imports.preview', () => {
  it('shows the first raw records (doc example)', () => {
    const world = newImportsWorld();
    prepareCategoryImport(world);
    assert.deepEqual(world.call('preview', { org: 'acme', import_id: 'IMP-1', limit: 2 }), {
      ok: true, import_id: 'IMP-1', columns: ['code', 'libellé', 'parent', 'méthode', 'durée'], records: 5,
      rows: [
        { record: 1, line: 2, fields: ['IT', 'Informatique', '', 'Declining', '60'] },
        { record: 2, line: 3, fields: ['IT-LAP', 'Portables; légers', 'IT', 'linear', '36'] },
      ],
    });
    assert.equal(world.call('preview', { org: 'acme', import_id: 'IMP-1' }).rows.length, 5);
  });

  it('reports INVALID_ARGUMENT, NOT_FOUND and FAILED_PRECONDITION', () => {
    const { call } = newImportsWorld();
    upload(call, 'F', '');
    assert.deepEqual(call('preview', { org: 'acme', import_id: 'F', limit: 51 }), ERR('INVALID_ARGUMENT'));
    assert.deepEqual(call('preview', { org: 'acme', import_id: 'NOPE' }), ERR('NOT_FOUND'));
    assert.deepEqual(call('preview', { org: 'acme', import_id: 'F' }), ERR('FAILED_PRECONDITION'));
  });
});
