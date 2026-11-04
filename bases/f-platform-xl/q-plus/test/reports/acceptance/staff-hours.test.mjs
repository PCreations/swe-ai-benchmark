import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { createAcmeWorld, csvText } from '../helpers/acme-world.mjs';

const world = createAcmeWorld();
const run = (args) => world.call('reports.staff_hours', args);
const BASE = { org: 'acme', from_week: '2026-W44', to_week: '@week' };

describe('reports.staff_hours (doc §5.5, §7.2)', () => {
  it('renders hours by employee and week in CSV, quoting names', () => {
    const response = run({ ...BASE, format: 'csv' });
    assert.deepEqual(response.params, { from_week: '2026-W44', to_week: '2026-W46', employee_id: null, status: null });
    assert.equal(response.row_count, 4);
    assert.equal(response.csv, csvText([
      'row_type,employee_id,name,week,shifts,worked_hours,regular_hours,overtime_hours',
      'detail,E1,"Zoé ""La"" Martin,",2026-W44,1,4.00,4.00,0.00',
      'detail,E1,"Zoé ""La"" Martin,",2026-W45,5,44.00,35.00,9.00',
      'subtotal,E1,"Zoé ""La"" Martin,",,6,48.00,39.00,9.00',
      'detail,E2,Paul,2026-W45,2,15.50,15.50,0.00',
      'detail,E2,Paul,2026-W46,1,4.00,4.00,0.00',
      'subtotal,E2,Paul,,3,19.50,19.50,0.00',
      'total,,,,9,67.50,58.50,9.00',
    ]));
  });

  it('renders by_week and totals in JSON', () => {
    const response = run(BASE);
    assert.deepEqual(response.by_week, [
      { week: '2026-W44', employees: 1, shift_count: 1, worked_minutes: 240, regular_minutes: 240, overtime_minutes: 0 },
      { week: '2026-W45', employees: 2, shift_count: 7, worked_minutes: 3570, regular_minutes: 3030, overtime_minutes: 540 },
      { week: '2026-W46', employees: 1, shift_count: 1, worked_minutes: 240, regular_minutes: 240, overtime_minutes: 0 },
    ]);
    assert.deepEqual(response.totals, { weeks: 3, shift_count: 9, worked_minutes: 4050, regular_minutes: 3510, overtime_minutes: 540 });
    assert.deepEqual(response.by_employee[0], {
      employee_id: 'E1', name: 'Zoé "La" Martin,', weeks: 2, shift_count: 6, worked_minutes: 2880, regular_minutes: 2340, overtime_minutes: 540,
    });
  });

  it('filters by employee and by current status', () => {
    assert.deepEqual(run({ ...BASE, employee_id: 'E2' }).rows.map((row) => row.week), ['2026-W45', '2026-W46']);
    assert.equal(run({ ...BASE, status: 'inactive' }).row_count, 0);
    assert.equal(run({ ...BASE, status: 'active' }).row_count, 4);
  });

  it('fails with NOT_FOUND for an unknown employee', () => {
    assert.deepEqual(run({ ...BASE, employee_id: 'E9' }), { ok: false, error: 'NOT_FOUND' });
  });

  it('fails with OUT_OF_RANGE beyond 26 weeks or with inverted weeks', () => {
    assert.deepEqual(run({ org: 'acme', from_week: '@week-26', to_week: '@week' }), { ok: false, error: 'OUT_OF_RANGE' });
    assert.equal(run({ org: 'acme', from_week: '@week-25', to_week: '@week' }).ok, true);
    assert.deepEqual(run({ org: 'acme', from_week: '2026-W46', to_week: '2026-W45' }), { ok: false, error: 'OUT_OF_RANGE' });
  });

  it('fails with INVALID_ARGUMENT for a week that does not exist', () => {
    assert.deepEqual(run({ org: 'acme', from_week: '2025-W53', to_week: '2026-W01' }), { ok: false, error: 'INVALID_ARGUMENT' });
    assert.equal(run({ org: 'acme', from_week: '2026-W53', to_week: '2026-W53' }).ok, true);
  });
});
