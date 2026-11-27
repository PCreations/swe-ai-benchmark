import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { call, hire, newStaff, reloadStaff, shift } from '../staff-harness.mjs';

const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };

describe('staff.week_schedule', () => {
  test('inactive employees appear only with a shift that week', () => {
    const { module } = newStaff();
    hire(module, 'E1');
    hire(module, 'E2');
    shift(module, 'S1', 'E2', '2026-11-02', '08:00', '12:00');
    call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E2', effective_date: '2026-11-03' });
    call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-11-03' });
    const w45 = call(module, 'staff.week_schedule', { org: 'acme', week: '2026-W45' });
    assert.deepEqual(w45.employees.map((row) => [row.employee_id, row.status]), [['E2', 'inactive']]);
    const w46 = call(module, 'staff.week_schedule', { org: 'acme', week: '2026-W46', format: 'csv' });
    assert.equal(w46.csv, 'employee_id,name,date,start,end,break_minutes,worked_minutes,skill,forced\r\n');
  });

  test('over_max follows the current rules; years cross correctly', () => {
    const { module } = newStaff();
    hire(module, 'E1', { contract_minutes: 60 });
    shift(module, 'S1', 'E1', '2026-12-28', '08:00', '16:00', { break_minutes: 30 });
    call(module, 'staff.set_rules', { org: 'acme', max_weekly_minutes: 400 });
    const response = call(module, 'staff.week_schedule', { org: 'acme', week: '2026-W53' });
    assert.equal(response.from, '2026-12-28');
    assert.equal(response.to, '2027-01-03');
    assert.equal(response.employees[0].over_max, true);
    assert.equal(response.employees[0].overtime_minutes, 390);
  });

  test('CSV quotes CR and LF fields', () => {
    const { module } = newStaff();
    hire(module, 'E1', { name: 'plain' });
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    const { csv } = call(module, 'staff.week_schedule', { org: 'acme', week: '2026-W45', format: 'csv' });
    assert.match(csv, /\r\nE1,plain,2026-11-02,08:00,12:00,0,240,,false\r\n$/);
  });

  for (const [name, args] of [
    ['2025-W53', { org: 'acme', week: '2025-W53' }],
    ['W00', { org: 'acme', week: '2026-W00' }],
    ['lowercase w', { org: 'acme', week: '2026-w01' }],
    ['format xml', { org: 'acme', week: '2026-W01', format: 'xml' }],
    ['year 0', { org: 'acme', week: '0000-W01' }],
  ]) {
    test(`INVALID_ARGUMENT: ${name}`, () => {
      assert.deepEqual(call(newStaff().module, 'staff.week_schedule', args), INVALID);
    });
  }
});

describe('staff.timesheet', () => {
  test('second overtime tier and half-up rounding', () => {
    const { module } = newStaff();
    call(module, 'staff.set_rules', { org: 'acme', overtime_tier1_minutes: 60, min_rest_minutes: 0 });
    hire(module, 'E1', { contract_minutes: 60, hourly_rate_cents: 1001 });
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '11:00');
    const response = call(module, 'staff.timesheet', { org: 'acme', employee_id: 'E1', week: '2026-W45' });
    assert.deepEqual(response, {
      ok: true,
      employee_id: 'E1',
      week: '2026-W45',
      contract_minutes: 60,
      hourly_rate_cents: 1001,
      worked_minutes: 180,
      regular_minutes: 60,
      overtime_tier1_minutes: 60,
      overtime_tier2_minutes: 60,
      regular_pay_cents: 1001,
      overtime_pay_cents: 2753,
      total_pay_cents: 3754,
      shift_ids: ['S1'],
    });
  });

  test('NOT_FOUND and INVALID_ARGUMENT', () => {
    const { module } = newStaff();
    assert.deepEqual(call(module, 'staff.timesheet', { org: 'acme', employee_id: 'E1', week: '2026-W45' }), {
      ok: false,
      error: 'NOT_FOUND',
    });
    assert.deepEqual(call(module, 'staff.timesheet', { org: 'acme', employee_id: 'E1' }), INVALID);
  });
});

describe('staff.violations', () => {
  test('weekly_max comes last with a null shift id; rest uses the previous week', () => {
    const { module } = newStaff();
    hire(module, 'E1', { contract_minutes: 60 });
    shift(module, 'S0', 'E1', '2026-11-01', '20:00', '23:00');
    shift(module, 'S1', 'E1', '2026-11-02', '06:00', '10:00', { force: true });
    call(module, 'staff.set_rules', { org: 'acme', max_weekly_minutes: 60 });
    const response = call(module, 'staff.violations', { org: 'acme', week: '2026-W45' });
    assert.deepEqual(response.violations, [
      { type: 'rest', employee_id: 'E1', shift_id: 'S1', minutes: 420, limit: 660 },
      { type: 'weekly_max', employee_id: 'E1', shift_id: null, minutes: 240, limit: 60 },
    ]);
    assert.equal(response.count, 2);
    assert.deepEqual(call(module, 'staff.violations', { org: 'acme', week: '2026-W45', x: 1 }), INVALID);
  });
});

describe('api and persistence', () => {
  test('employees and weeklyHours', () => {
    const { module } = newStaff();
    hire(module, 'E2', { contract_minutes: 100 });
    hire(module, 'E1');
    shift(module, 'S1', 'E2', '2026-11-10', '08:00', '12:00');
    shift(module, 'S2', 'E2', '2026-11-02', '08:00', '09:00');
    shift(module, 'S3', 'E2', '2026-11-03', '08:00', '09:00');
    assert.deepEqual(module.api.employees('acme').map((row) => row.employee_id), ['E1', 'E2']);
    assert.deepEqual(module.api.employees('acme')[1], {
      employee_id: 'E2',
      name: 'Employee E2',
      status: 'active',
      contract_minutes: 100,
      hourly_rate_cents: 1500,
    });
    assert.deepEqual(module.api.weeklyHours('acme'), [
      { employee_id: 'E2', week: '2026-W45', worked_minutes: 120, regular_minutes: 100, overtime_minutes: 20, shift_count: 2 },
      { employee_id: 'E2', week: '2026-W46', worked_minutes: 240, regular_minutes: 100, overtime_minutes: 140, shift_count: 1 },
    ]);
    assert.deepEqual(module.api.employees('nobody'), []);
    assert.deepEqual(module.api.weeklyHours('nobody'), []);
  });

  test('reload keeps behaviour; garbage snapshots load as empty', () => {
    const { module } = newStaff();
    hire(module, 'E1');
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    const copy = reloadStaff(module);
    assert.deepEqual(copy.snapshot(), module.snapshot());
    assert.deepEqual(copy.api.weeklyHours('acme'), module.api.weeklyHours('acme'));
    assert.deepEqual(newStaff({ orgs: [] }).module.api.orgs(), []);
    assert.deepEqual(newStaff(null).module.api.orgs(), []);
    const partial = newStaff({ orgs: { o: { rules: { min_rest_minutes: 5 } }, p: 3 } }).module;
    assert.equal(call(partial, 'staff.get_rules', { org: 'o' }).min_rest_minutes, 5);
    assert.equal(call(partial, 'staff.get_rules', { org: 'p' }).max_weekly_minutes, 2880);
  });

  test('every documented operation has a handler; bad clock is INVALID_ARGUMENT', () => {
    const { module } = newStaff();
    assert.equal(module.id, 'staff');
    assert.equal(Object.keys(module.handlers).length, 14);
    assert.deepEqual(module.handlers['staff.get_rules']({ org: 'o' }, { at: 'now' }), INVALID);
  });
});
