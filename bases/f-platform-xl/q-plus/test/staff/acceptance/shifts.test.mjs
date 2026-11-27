import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { call, hire, newStaff, shift } from '../staff-harness.mjs';

const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };
const NOT_FOUND = { ok: false, error: 'NOT_FOUND' };
const FAILED = { ok: false, error: 'FAILED_PRECONDITION' };
const OUT_OF_RANGE = { ok: false, error: 'OUT_OF_RANGE' };
const CONFLICT = { ok: false, error: 'CONFLICT' };
const EXHAUSTED = { ok: false, error: 'RESOURCE_EXHAUSTED' };

function team() {
  const { module, tracker } = newStaff();
  hire(module, 'E1', { skills: ['bar'] });
  hire(module, 'E2');
  return { module, tracker };
}

describe('staff.add_shift', () => {
  test('a shift with start = end lasts 1440 minutes', () => {
    const { module } = team();
    call(module, 'staff.set_rules', { org: 'acme', max_shift_minutes: 1440 });
    const response = shift(module, 'S1', 'E1', '2026-11-02', '06:00', '06:00', { break_minutes: 60, force: true });
    assert.equal(response.duration_minutes, 1440);
    assert.equal(response.ends_at, '2026-11-03T06:00');
  });

  test('a shift starting Sunday counts entirely in its week', () => {
    const { module } = team();
    const response = shift(module, 'S1', 'E1', '2026-11-08', '23:00', '03:00');
    assert.equal(response.week, '2026-W45');
    const nextWeek = call(module, 'staff.timesheet', { org: 'acme', employee_id: 'E1', week: '2026-W46' });
    assert.equal(nextWeek.worked_minutes, 0);
  });

  for (const [name, extra] of [
    ['start 24:00', { start: '24:00' }],
    ['start 23:60', { start: '23:60' }],
    ['end 24:01', { end: '24:01' }],
    ['end H:MM', { end: '9:00' }],
    ['break 181', { break_minutes: 181 }],
    ['force null', { force: null }],
    ['force string', { force: 'true' }],
    ['bad date', { date: '2026-11-31' }],
    ['unknown field', { note: 'x' }],
  ]) {
    test(`INVALID_ARGUMENT: ${name}`, () => {
      const { module } = team();
      assert.deepEqual(shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00', extra), INVALID);
    });
  }

  test('ALREADY_EXISTS across employees, then NOT_FOUND employee', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    assert.deepEqual(shift(module, 'S1', 'E2', '2026-11-03', '08:00', '12:00'), { ok: false, error: 'ALREADY_EXISTS' });
    assert.deepEqual(shift(module, 'S2', 'E9', '2026-11-03', '08:00', '12:00'), NOT_FOUND);
  });

  test('C1: inactive employee, even with force', () => {
    const { module } = team();
    call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E2', effective_date: '2026-01-01' });
    assert.deepEqual(shift(module, 'S1', 'E2', '2026-11-02', '08:00', '12:00', { force: true }), FAILED);
  });

  test('C3: break as long as the shift; C4: shift longer than the maximum', () => {
    const { module } = team();
    assert.deepEqual(shift(module, 'S1', 'E1', '2026-11-02', '08:00', '09:00', { break_minutes: 60 }), OUT_OF_RANGE);
    assert.deepEqual(shift(module, 'S1', 'E1', '2026-11-02', '08:00', '18:01', { break_minutes: 60, force: true }), OUT_OF_RANGE);
  });

  test('C5 boundary: 360 worked minutes need no break', () => {
    const { module } = team();
    assert.equal(shift(module, 'S1', 'E1', '2026-11-02', '08:00', '14:00').ok, true);
    assert.deepEqual(shift(module, 'S2', 'E1', '2026-11-03', '08:00', '14:20', { break_minutes: 19 }), OUT_OF_RANGE);
    assert.equal(shift(module, 'S2', 'E1', '2026-11-03', '08:00', '14:20', { break_minutes: 20 }).ok, true);
  });

  test('C6: contiguous shifts do not overlap but rest still applies; forced overlap is refused', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    assert.deepEqual(shift(module, 'S2', 'E1', '2026-11-02', '11:59', '13:00', { force: true }), CONFLICT);
    assert.deepEqual(shift(module, 'S2', 'E1', '2026-11-02', '12:00', '13:00'), FAILED);
    assert.equal(shift(module, 'S2', 'E1', '2026-11-02', '12:00', '13:00', { force: true }).ok, true);
  });

  test('C7 checks the next shift too; min_rest 0 never fails', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-03', '08:00', '12:00');
    assert.deepEqual(shift(module, 'S2', 'E1', '2026-11-02', '20:00', '23:00'), FAILED);
    call(module, 'staff.set_rules', { org: 'acme', min_rest_minutes: 0 });
    assert.equal(shift(module, 'S2', 'E1', '2026-11-02', '20:00', '23:00').ok, true);
  });

  test('C8: other weeks do not count', () => {
    const { module } = newStaff();
    assert.equal(call(module, 'staff.set_rules', { org: 'acme', max_weekly_minutes: 480, min_rest_minutes: 0 }).ok, true);
    hire(module, 'E3', { contract_minutes: 0 });
    shift(module, 'S1', 'E3', '2026-11-08', '08:00', '16:00', { break_minutes: 30 });
    assert.equal(shift(module, 'S2', 'E3', '2026-11-09', '08:00', '16:00', { break_minutes: 30 }).ok, true);
    assert.deepEqual(shift(module, 'S3', 'E3', '2026-11-10', '08:00', '09:00'), EXHAUSTED);
  });

  test('a failed shift creation records nothing', () => {
    const { module, tracker } = team();
    const before = tracker.dirty;
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00', { skill: 'chef' });
    assert.equal(tracker.dirty, before);
    assert.equal(call(module, 'staff.get_employee', { org: 'acme', employee_id: 'E1' }).shift_count, 0);
  });
});

describe('staff.update_shift', () => {
  test('a forced shift updated without force is re-checked and unforced', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    shift(module, 'S2', 'E1', '2026-11-02', '13:00', '14:00', { force: true });
    assert.deepEqual(call(module, 'staff.update_shift', { org: 'acme', shift_id: 'S2', break_minutes: 10 }), FAILED);
    const moved = call(module, 'staff.update_shift', { org: 'acme', shift_id: 'S2', date: '2026-11-04' });
    assert.equal(moved.forced, false);
    assert.equal(moved.start, '13:00');
  });

  test('the shift itself is excluded from the other shifts', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    assert.equal(call(module, 'staff.update_shift', { org: 'acme', shift_id: 'S1', end: '13:00' }).duration_minutes, 300);
  });

  test('skill can be set and removed', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    assert.equal(call(module, 'staff.update_shift', { org: 'acme', shift_id: 'S1', skill: 'bar' }).skill, 'bar');
    assert.deepEqual(call(module, 'staff.update_shift', { org: 'acme', shift_id: 'S1', skill: 'chef' }), FAILED);
  });

  test('INVALID_ARGUMENT (force alone), NOT_FOUND', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    assert.deepEqual(call(module, 'staff.update_shift', { org: 'acme', shift_id: 'S1', force: true }), INVALID);
    assert.deepEqual(call(module, 'staff.update_shift', { org: 'acme', shift_id: 'S1', date: null }), INVALID);
    assert.deepEqual(call(module, 'staff.update_shift', { org: 'acme', shift_id: 'S9', end: '13:00' }), NOT_FOUND);
  });

  test('C1 for a departed employee whose earlier shift remains', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-11-03' });
    assert.deepEqual(call(module, 'staff.update_shift', { org: 'acme', shift_id: 'S1', end: '13:00' }), FAILED);
  });
});

describe('staff.reassign_shift / remove_shift', () => {
  test('reassign errors in documented order', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00', { skill: 'bar' });
    assert.deepEqual(call(module, 'staff.reassign_shift', { org: 'acme', shift_id: 'S1' }), INVALID);
    assert.deepEqual(call(module, 'staff.reassign_shift', { org: 'acme', shift_id: 'S9', employee_id: 'E9' }), NOT_FOUND);
    assert.deepEqual(call(module, 'staff.reassign_shift', { org: 'acme', shift_id: 'S1', employee_id: 'E9' }), NOT_FOUND);
    assert.deepEqual(call(module, 'staff.reassign_shift', { org: 'acme', shift_id: 'S1', employee_id: 'E1' }), CONFLICT);
    assert.deepEqual(call(module, 'staff.reassign_shift', { org: 'acme', shift_id: 'S1', employee_id: 'E2' }), FAILED);
  });

  test('reassign checks overlap with the new employee and keeps force', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    shift(module, 'S2', 'E2', '2026-11-02', '13:00', '14:00');
    assert.deepEqual(call(module, 'staff.reassign_shift', { org: 'acme', shift_id: 'S1', employee_id: 'E2' }), FAILED);
    const forced = call(module, 'staff.reassign_shift', { org: 'acme', shift_id: 'S1', employee_id: 'E2', force: true });
    assert.equal(forced.forced, true);
    assert.equal(forced.week_worked_minutes, 300);
  });

  test('remove works for inactive employees; errors', () => {
    const { module } = team();
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00');
    call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-12-01' });
    assert.deepEqual(call(module, 'staff.remove_shift', { org: 'acme', shift_id: 'S1' }), {
      ok: true,
      shift_id: 'S1',
      employee_id: 'E1',
      week: '2026-W45',
    });
    assert.deepEqual(call(module, 'staff.remove_shift', { org: 'acme', shift_id: 'S1' }), NOT_FOUND);
    assert.deepEqual(call(module, 'staff.remove_shift', { org: 'acme', shift_id: 'S1', force: true }), INVALID);
  });
});
