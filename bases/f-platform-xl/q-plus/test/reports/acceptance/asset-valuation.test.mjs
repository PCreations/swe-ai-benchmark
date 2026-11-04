import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createAcmeWorld, csvText, DOC_AT } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const run = (args) => world.call('reports.asset_valuation', args);

describe('reports.asset_valuation (doc §5.1, §7.2)', () => {
  it('values the fleet by direct category at a date', () => {
    assert.deepEqual(run({ org: 'acme', as_of: '2026-06-30' }), {
      ok: true, report: 'asset_valuation', generated_at: DOC_AT,
      params: { as_of: '2026-06-30', category_id: null, group_by: 'category', sort: 'category' },
      format: 'json', row_count: 3,
      rows: [
        { category_id: 'FURN', name: 'Mobilier', depth: 1, count: 1, cost_cents: 250000, accumulated_cents: 58000, book_value_cents: 192000, depreciation_bp: 2320 },
        { category_id: 'IT', name: 'Informatique', depth: 1, count: 1, cost_cents: 1200000, accumulated_cents: 488250, book_value_cents: 711750, depreciation_bp: 4069 },
        { category_id: 'IT-LAP', name: 'Portables', depth: 2, count: 1, cost_cents: 180000, accumulated_cents: 35000, book_value_cents: 145000, depreciation_bp: 1944 },
      ],
      next_cursor: null,
      by_method: [
        { method: 'linear', count: 2, cost_cents: 430000, accumulated_cents: 93000, book_value_cents: 337000, depreciation_bp: 2163 },
        { method: 'declining', count: 1, cost_cents: 1200000, accumulated_cents: 488250, book_value_cents: 711750, depreciation_bp: 4069 },
        { method: 'none', count: 0, cost_cents: 0, accumulated_cents: 0, book_value_cents: 0, depreciation_bp: null },
      ],
      totals: { count: 3, cost_cents: 1630000, accumulated_cents: 581250, book_value_cents: 1048750, depreciation_bp: 3566 },
    });
  });

  it('groups by root, sorts by book value and renders CSV', () => {
    const response = run({ org: 'acme', as_of: '2026-06-30', group_by: 'root', sort: 'book_value', format: 'csv' });
    assert.equal(response.row_count, 2);
    assert.equal(response.csv, csvText([
      'row_type,category_id,name,count,cost,accumulated,book_value,depreciation_pct',
      'detail,IT,Informatique,2,13800.00,5232.50,8567.50,37.92',
      'detail,FURN,Mobilier,1,2500.00,580.00,1920.00,23.20',
      'total,,,3,16300.00,5812.50,10487.50,35.66',
    ]));
  });

  it('restricts to a category and its descendants', () => {
    const response = run({ org: 'acme', as_of: '2026-06-30', category_id: 'IT' });
    assert.deepEqual(response.rows.map((row) => row.category_id), ['IT', 'IT-LAP']);
    assert.equal(response.totals.count, 2);
  });

  it('defaults as_of to @today and counts the retired item only before its disposal', () => {
    assert.equal(run({ org: 'acme' }).params.as_of, '2026-11-15');
    assert.equal(run({ org: 'acme', as_of: '2026-01-31' }).totals.count, 4);
  });

  it('reads an unknown organization as empty', () => {
    const response = run({ org: 'nobody' });
    assert.equal(response.row_count, 0);
    assert.deepEqual(response.totals, { count: 0, cost_cents: 0, accumulated_cents: 0, book_value_cents: 0, depreciation_bp: null });
  });

  it('fails with NOT_FOUND for an unknown category', () => {
    assert.deepEqual(run({ org: 'acme', category_id: 'NOPE' }), { ok: false, error: 'NOT_FOUND' });
  });

  it('fails with INVALID_ARGUMENT on a malformed call', () => {
    for (const args of [
      null, { org: 'ACME' }, { org: 'acme', extra: 1 }, { org: 'acme', as_of: '2026-02-29' },
      { org: 'acme', as_of: '@month' }, { org: 'acme', group_by: 'x' }, { org: 'acme', category_id: null },
      { org: 'acme', format: 'csv', limit: 5 }, { org: 'acme', cursor: 'r:0' }, { org: 'acme', limit: 101 },
    ]) assert.deepEqual(run(args), { ok: false, error: 'INVALID_ARGUMENT' }, JSON.stringify(args));
  });

  it('fails with OUT_OF_RANGE when a relative date resolves before 2000', () => {
    const response = world.call('reports.asset_valuation', { org: 'acme', as_of: '@today-3660' }, '2005-01-01T00:00:00Z');
    assert.deepEqual(response, { ok: false, error: 'OUT_OF_RANGE' });
  });

  it('fails with OUT_OF_RANGE for a cursor beyond row_count', () => {
    assert.deepEqual(run({ org: 'acme', as_of: '2026-06-30', cursor: 'r:4' }), { ok: false, error: 'OUT_OF_RANGE' });
    assert.deepEqual(run({ org: 'acme', as_of: '2026-06-30', cursor: 'r:3' }).rows, []);
  });
});
