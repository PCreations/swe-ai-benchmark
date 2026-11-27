import { test } from 'node:test';
import assert from 'node:assert/strict';
import { call, newStaff, reloadStaff } from '../staff-harness.mjs';

test('the documented §10 scenario replays exactly, across a reload at each step', () => {
  let { module } = newStaff();
  const step = (op, args, expected, at = '2026-11-01T08:00:00Z') => {
    const response = call(module, op, args, at);
    if (expected !== undefined) {
      assert.deepEqual(response, expected, `${op} ${JSON.stringify(args)}`);
    }
    module = reloadStaff(module);
    return response;
  };
  const rules = (max, shiftMax = 600) => ({
    ok: true,
    org: 'acme',
    max_weekly_minutes: max,
    min_rest_minutes: 660,
    max_shift_minutes: shiftMax,
    overtime_tier1_minutes: 480,
  });
  step('staff.get_rules', { org: 'acme' }, rules(2880));
  step('staff.set_rules', { org: 'acme', max_weekly_minutes: 2700 }, rules(2700));
  step('staff.set_rules', { org: 'acme' }, { ok: false, error: 'INVALID_ARGUMENT' });
  const zoe = 'Zoé "La" Martin,';
  step(
    'staff.hire',
    {
      org: 'acme',
      employee_id: 'E1',
      name: ' Zoé  "La" Martin, ',
      contract_minutes: 2100,
      hourly_rate_cents: 1500,
      skills: ['cashier', 'bar', 'cashier'],
    },
    {
      ok: true,
      employee_id: 'E1',
      name: zoe,
      status: 'active',
      contract_minutes: 2100,
      hourly_rate_cents: 1500,
      skills: ['bar', 'cashier'],
      hired_at: '2026-11-01T08:00:00Z',
      end_date: null,
      deactivated_at: null,
      shift_count: 0,
    },
  );
  const paul = { org: 'acme', employee_id: 'E2', name: 'Paul', hourly_rate_cents: 1200 };
  step('staff.hire', { ...paul, contract_minutes: 2800 }, { ok: false, error: 'OUT_OF_RANGE' });
  const hired = step('staff.hire', { ...paul, contract_minutes: 1200 });
  assert.equal(hired.contract_minutes, 1200);
  step('staff.set_rules', { org: 'acme', max_weekly_minutes: 1000 }, { ok: false, error: 'FAILED_PRECONDITION' });

  const at = '2026-11-01T09:00:00Z';
  const add = (args, expected) => step('staff.add_shift', { org: 'acme', ...args }, expected, at);
  add(
    { shift_id: 'S1', employee_id: 'E1', date: '2026-11-02', start: '08:00', end: '16:30', break_minutes: 30, skill: 'bar' },
    {
      ok: true,
      shift_id: 'S1',
      employee_id: 'E1',
      date: '2026-11-02',
      start: '08:00',
      end: '16:30',
      starts_at: '2026-11-02T08:00',
      ends_at: '2026-11-02T16:30',
      break_minutes: 30,
      duration_minutes: 510,
      worked_minutes: 480,
      week: '2026-W45',
      skill: 'bar',
      forced: false,
      week_worked_minutes: 480,
    },
  );
  add({ shift_id: 'S2', employee_id: 'E1', date: '2026-11-02', start: '16:00', end: '18:00' }, { ok: false, error: 'CONFLICT' });
  const s2 = { shift_id: 'S2', employee_id: 'E1', date: '2026-11-03', start: '02:00', end: '06:00' };
  add(s2, { ok: false, error: 'FAILED_PRECONDITION' });
  const forced = add({ ...s2, force: true });
  assert.equal(forced.duration_minutes, 240);
  assert.equal(forced.forced, true);
  assert.equal(forced.skill, null);
  assert.equal(forced.week_worked_minutes, 720);
  const outOfRange = { ok: false, error: 'OUT_OF_RANGE' };
  add({ shift_id: 'S3', employee_id: 'E1', date: '2026-11-03', start: '20:00', end: '06:00' }, outOfRange);
  add({ shift_id: 'S3', employee_id: 'E1', date: '2026-11-03', start: '22:00', end: '06:00', break_minutes: 10 }, outOfRange);
  const s3 = add({ shift_id: 'S3', employee_id: 'E1', date: '2026-11-04', start: '20:00', end: '05:00', break_minutes: 30 });
  assert.equal(s3.starts_at, '2026-11-04T20:00');
  assert.equal(s3.ends_at, '2026-11-05T05:00');
  assert.equal(s3.duration_minutes, 540);
  assert.equal(s3.worked_minutes, 510);
  assert.equal(s3.week_worked_minutes, 1230);
  add({ shift_id: 'S4', employee_id: 'E1', date: '2026-11-05', start: '18:00', end: '23:00', skill: 'chef' }, {
    ok: false,
    error: 'FAILED_PRECONDITION',
  });
  const s4 = add({ shift_id: 'S4', employee_id: 'E1', date: '2026-11-06', start: '08:00', end: '18:00', break_minutes: 60 });
  assert.equal(s4.worked_minutes, 540);
  assert.equal(s4.week_worked_minutes, 1770);
  const s5 = add({ shift_id: 'S5', employee_id: 'E1', date: '2026-11-07', start: '08:00', end: '18:00', break_minutes: 60 });
  assert.equal(s5.week_worked_minutes, 2310);
  add({ shift_id: 'S6', employee_id: 'E1', date: '2026-11-08', start: '08:00', end: '18:00', break_minutes: 60 }, {
    ok: false,
    error: 'RESOURCE_EXHAUSTED',
  });
  const s7 = add({ shift_id: 'S7', employee_id: 'E1', date: '2026-11-08', start: '22:00', end: '24:00', force: true });
  assert.equal(s7.end, '24:00');
  assert.equal(s7.ends_at, '2026-11-09T00:00');
  assert.equal(s7.week_worked_minutes, 2430);
  const s8 = add({ shift_id: 'S8', employee_id: 'E2', date: '2026-11-08', start: '22:00', end: '02:00' });
  assert.equal(s8.ends_at, '2026-11-09T02:00');
  assert.equal(s8.week, '2026-W45');

  step('staff.timesheet', { org: 'acme', employee_id: 'E1', week: '2026-W45' }, {
    ok: true,
    employee_id: 'E1',
    week: '2026-W45',
    contract_minutes: 2100,
    hourly_rate_cents: 1500,
    worked_minutes: 2430,
    regular_minutes: 2100,
    overtime_tier1_minutes: 330,
    overtime_tier2_minutes: 0,
    regular_pay_cents: 52500,
    overtime_pay_cents: 10313,
    total_pay_cents: 62813,
    shift_ids: ['S1', 'S2', 'S3', 'S4', 'S5', 'S7'],
  });
  const rest = { type: 'rest', employee_id: 'E1', shift_id: 'S2', minutes: 570, limit: 660 };
  step('staff.violations', { org: 'acme', week: '2026-W45' }, { ok: true, week: '2026-W45', count: 1, violations: [rest] });
  step('staff.set_rules', { org: 'acme', max_shift_minutes: 480 }, rules(2700, 480));
  const maxShift = (id, minutes) => ({ type: 'max_shift', employee_id: 'E1', shift_id: id, minutes, limit: 480 });
  step('staff.violations', { org: 'acme', week: '2026-W45' }, {
    ok: true,
    week: '2026-W45',
    count: 5,
    violations: [maxShift('S1', 510), maxShift('S3', 540), maxShift('S4', 600), maxShift('S5', 600), rest],
  });

  const json = step('staff.week_schedule', { org: 'acme', week: '2026-W45' });
  assert.equal(json.from, '2026-11-02');
  assert.equal(json.to, '2026-11-08');
  assert.equal(json.format, 'json');
  const [e1, e2] = json.employees;
  assert.deepEqual({ ...e1, shifts: e1.shifts.map((item) => item.shift_id) }, {
    employee_id: 'E1',
    name: zoe,
    status: 'active',
    contract_minutes: 2100,
    worked_minutes: 2430,
    overtime_minutes: 330,
    over_max: false,
    days: [480, 240, 510, 0, 540, 540, 120],
    shifts: ['S1', 'S2', 'S3', 'S4', 'S5', 'S7'],
  });
  const { ok: s8ok, week_worked_minutes: s8week, ...s8view } = s8;
  assert.equal(s8ok, true);
  assert.equal(s8week, 240);
  assert.deepEqual(e2.shifts, [s8view]);
  assert.deepEqual(e2.days, [0, 0, 0, 0, 0, 0, 240]);
  assert.equal(e2.over_max, false);
  assert.deepEqual(json.totals, { worked_minutes: 2670, overtime_minutes: 330, shift_count: 7 });
  const quoted = '"Zoé ""La"" Martin,"';
  step('staff.week_schedule', { org: 'acme', week: '2026-W45', format: 'csv' }, {
    ok: true,
    week: '2026-W45',
    from: '2026-11-02',
    to: '2026-11-08',
    format: 'csv',
    csv:
      'employee_id,name,date,start,end,break_minutes,worked_minutes,skill,forced\r\n' +
      `E1,${quoted},2026-11-02,08:00,16:30,30,480,bar,false\r\n` +
      `E1,${quoted},2026-11-03,02:00,06:00,0,240,,true\r\n` +
      `E1,${quoted},2026-11-04,20:00,05:00,30,510,,false\r\n` +
      `E1,${quoted},2026-11-06,08:00,18:00,60,540,,false\r\n` +
      `E1,${quoted},2026-11-07,08:00,18:00,60,540,,false\r\n` +
      `E1,${quoted},2026-11-08,22:00,24:00,0,120,,true\r\n` +
      'E2,Paul,2026-11-08,22:00,02:00,0,240,,false\r\n',
  });

  step('staff.update_shift', { org: 'acme', shift_id: 'S2', start: '03:00' }, { ok: false, error: 'FAILED_PRECONDITION' });
  const moved = {
    shift_id: 'S2',
    date: '2026-11-10',
    start: '09:00',
    end: '12:00',
    starts_at: '2026-11-10T09:00',
    ends_at: '2026-11-10T12:00',
    break_minutes: 0,
    duration_minutes: 180,
    worked_minutes: 180,
    week: '2026-W46',
    skill: null,
    forced: false,
  };
  step('staff.update_shift', { org: 'acme', shift_id: 'S2', date: '2026-11-10', start: '09:00', end: '12:00', skill: null }, {
    ok: true,
    employee_id: 'E1',
    ...moved,
    week_worked_minutes: 180,
  });
  const reassigned = step('staff.reassign_shift', { org: 'acme', shift_id: 'S2', employee_id: 'E2' });
  assert.deepEqual(reassigned, {
    ok: true,
    ...moved,
    employee_id: 'E2',
    previous_employee_id: 'E1',
    week_worked_minutes: 180,
  });
  assert.deepEqual(Object.keys(reassigned).slice(-2), ['previous_employee_id', 'week_worked_minutes']);
  step('staff.reassign_shift', { org: 'acme', shift_id: 'S2', employee_id: 'E2' }, { ok: false, error: 'CONFLICT' });
  const page = step('staff.list_employees', { org: 'acme', limit: 1 });
  assert.deepEqual(page.employees.map((employee) => [employee.employee_id, employee.shift_count]), [['E1', 5]]);
  assert.equal(page.next_cursor, 'E1');
  step('staff.list_employees', { org: 'acme', cursor: 'E1', skill: 'bar' }, { ok: true, employees: [], next_cursor: null });
  const later = '2026-11-02T09:00:00Z';
  step('staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-11-07' }, {
    ok: true,
    employee_id: 'E1',
    status: 'inactive',
    end_date: '2026-11-07',
    removed_shifts: ['S5', 'S7'],
  }, later);
  step('staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-11-07' }, {
    ok: false,
    error: 'FAILED_PRECONDITION',
  }, later);
  step('staff.get_employee', { org: 'acme', employee_id: 'E1' }, {
    ok: true,
    employee_id: 'E1',
    name: zoe,
    status: 'inactive',
    contract_minutes: 2100,
    hourly_rate_cents: 1500,
    skills: ['bar', 'cashier'],
    hired_at: '2026-11-01T08:00:00Z',
    end_date: '2026-11-07',
    deactivated_at: '2026-11-02T09:00:00Z',
    shift_count: 3,
  }, later);
  step('staff.timesheet', { org: 'acme', employee_id: 'E1', week: '2025-W53' }, { ok: false, error: 'INVALID_ARGUMENT' });
});
