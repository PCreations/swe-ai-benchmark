import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createAcmeWorld, csvText } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const run = (args) => world.call('reports.stock_movements', args);
const BASE = { org: 'acme', from_month: '2026-01', to_month: '2026-03' };

describe('reports.stock_movements (doc §5.2, §7.2)', () => {
  it('renders cells by location and month in CSV', () => {
    const response = run({ ...BASE, format: 'csv' });
    assert.deepEqual(response.params, { from_month: '2026-01', to_month: '2026-03', location: null, item_id: null });
    assert.equal(response.row_count, 5);
    assert.equal(response.csv, csvText([
      'row_type,location,month,movements,in,out,transfer_in,transfer_out,adjustment,disposed,net',
      'detail,ANNEX,2026-01,2,1,0,5,0,0,0,6',
      'detail,ANNEX,2026-03,1,0,0,0,0,0,1,-1',
      'subtotal,ANNEX,,3,1,0,5,0,0,1,5',
      'detail,DC1,2026-01,1,1,0,0,0,0,0,1',
      'subtotal,DC1,,1,1,0,0,0,0,0,1',
      'detail,HQ,2026-01,3,23,0,0,5,0,0,18',
      'detail,HQ,2026-02,3,2,1,0,0,-1,0,0',
      'subtotal,HQ,,6,25,1,0,5,-1,0,18',
      'total,,,10,27,1,5,5,-1,1,24',
    ]));
  });

  it('paginates by row rank with totals over every row', () => {
    const first = run({ ...BASE, limit: 2 });
    assert.deepEqual(first.rows.map((row) => `${row.location}/${row.month}`), ['ANNEX/2026-01', 'ANNEX/2026-03']);
    assert.equal(first.next_cursor, 'r:2');
    const second = run({ ...BASE, limit: 2, cursor: 'r:2' });
    assert.deepEqual(second.rows.map((row) => `${row.location}/${row.month}`), ['DC1/2026-01', 'HQ/2026-01']);
    assert.equal(second.next_cursor, 'r:4');
    assert.deepEqual(second.by_location, first.by_location);
    assert.deepEqual(second.totals, first.totals);
    assert.equal(run({ ...BASE, limit: 2, cursor: 'r:4' }).next_cursor, null);
  });

  it('describes a row with the eight quantities', () => {
    assert.deepEqual(run(BASE).rows[0], {
      location: 'ANNEX', month: '2026-01', movements: 2, in_qty: 1, out_qty: 0, transfer_in: 5,
      transfer_out: 0, adjustment: 0, disposed: 0, net: 6,
    });
    assert.deepEqual(run(BASE).totals, {
      movements: 10, in_qty: 27, out_qty: 1, transfer_in: 5, transfer_out: 5, adjustment: -1, disposed: 1, net: 24,
    });
  });

  it('keeps only the normalized location, a transfer showing only its half', () => {
    const response = run({ ...BASE, location: 'hq' });
    assert.equal(response.params.location, 'HQ');
    assert.deepEqual(response.rows.map((row) => row.month), ['2026-01', '2026-02']);
    assert.equal(response.rows[0].transfer_out, 5);
    assert.equal(response.rows[0].transfer_in, 0);
  });

  it('restricts to one item, retired items included', () => {
    const response = run({ ...BASE, item_id: 'EQ-4' });
    assert.deepEqual(response.rows.map((row) => `${row.location}/${row.month}`), ['ANNEX/2026-01', 'ANNEX/2026-03']);
  });

  it('fails with NOT_FOUND for an unknown item', () => {
    assert.deepEqual(run({ ...BASE, item_id: 'EQ-9' }), { ok: false, error: 'NOT_FOUND' });
  });

  it('fails with OUT_OF_RANGE for a cursor beyond row_count, a long or inverted interval', () => {
    assert.deepEqual(run({ ...BASE, cursor: 'r:9' }), { ok: false, error: 'OUT_OF_RANGE' });
    assert.deepEqual(run({ org: 'acme', from_month: '@month-24', to_month: '@month' }), { ok: false, error: 'OUT_OF_RANGE' });
    assert.deepEqual(run({ org: 'acme', from_month: '2026-03', to_month: '2026-01' }), { ok: false, error: 'OUT_OF_RANGE' });
    assert.equal(run({ org: 'acme', from_month: '@month-23', to_month: '@month' }).ok, true);
  });

  it('checks the interval before the item (step 3 before step 4)', () => {
    assert.deepEqual(run({ org: 'acme', from_month: '2026-03', to_month: '2026-01', item_id: 'EQ-9' }), { ok: false, error: 'OUT_OF_RANGE' });
  });

  it('fails with INVALID_ARGUMENT for paging in CSV and malformed months', () => {
    const invalid = { ok: false, error: 'INVALID_ARGUMENT' };
    assert.deepEqual(run({ org: 'acme', from_month: '@month-11', to_month: '@month', format: 'csv', limit: 2 }), invalid);
    assert.deepEqual(run({ org: 'acme', from_month: '2026-13', to_month: '2026-12' }), invalid);
    assert.deepEqual(run({ org: 'acme', from_month: '@month-01', to_month: '@month' }), invalid);
    assert.deepEqual(run({ org: 'acme', from_month: '2026-01' }), invalid);
    assert.deepEqual(run({ ...BASE, location: 'TOO-LONG-LOCATION' }), invalid);
  });
});
