import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { call, hire, newStaff, shift } from '../staff-harness.mjs';

const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };
const NOT_FOUND = { ok: false, error: 'NOT_FOUND' };
const FAILED = { ok: false, error: 'FAILED_PRECONDITION' };
const OUT_OF_RANGE = { ok: false, error: 'OUT_OF_RANGE' };

describe('staff.set_rules / get_rules', () => {
  test('replaces only supplied fields; bounds are inclusive', () => {
    const { module, tracker } = newStaff();
    const response = call(module, 'staff.set_rules', {
      org: 'o',
      min_rest_minutes: 0,
      max_shift_minutes: 1440,
      overtime_tier1_minutes: 2400,
    });
    assert.deepEqual(response, {
      ok: true,
      org: 'o',
      max_weekly_minutes: 2880,
      min_rest_minutes: 0,
      max_shift_minutes: 1440,
      overtime_tier1_minutes: 2400,
    });
    assert.equal(tracker.dirty, 1);
    assert.deepEqual(call(module, 'staff.get_rules', { org: 'o' }), response);
    assert.deepEqual(module.api.orgs(), ['o']);
  });

  for (const [name, args] of [
    ['no rule', { org: 'o' }],
    ['below bound', { org: 'o', max_weekly_minutes: 59 }],
    ['above bound', { org: 'o', min_rest_minutes: 1441 }],
    ['null rule', { org: 'o', max_shift_minutes: null }],
    ['non integer', { org: 'o', overtime_tier1_minutes: 1.5 }],
    ['unknown field', { org: 'o', max_weekly_minutes: 100, extra: true }],
    ['array args', [{ org: 'o' }]],
  ]) {
    test(`set_rules INVALID_ARGUMENT: ${name}`, () => {
      const { module } = newStaff();
      assert.deepEqual(call(module, 'staff.set_rules', args), INVALID);
      assert.deepEqual(module.api.orgs(), []);
    });
  }

  test('set_rules FAILED_PRECONDITION only for active contracts', () => {
    const { module } = newStaff();
    hire(module, 'E1', { contract_minutes: 2000 });
    assert.deepEqual(call(module, 'staff.set_rules', { org: 'acme', max_weekly_minutes: 1999 }), FAILED);
    assert.equal(call(module, 'staff.set_rules', { org: 'acme', max_weekly_minutes: 2000 }).ok, true);
    call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-01-01' });
    assert.equal(call(module, 'staff.set_rules', { org: 'acme', max_weekly_minutes: 60 }).ok, true);
  });

  test('get_rules of an unknown org gives defaults without recording it', () => {
    const { module } = newStaff();
    assert.equal(call(module, 'staff.get_rules', { org: 'x' }).max_weekly_minutes, 2880);
    assert.deepEqual(call(module, 'staff.get_rules', { org: '_x' }), INVALID);
    assert.deepEqual(module.api.orgs(), []);
  });
});

describe('staff.hire', () => {
  for (const [name, extra] of [
    ['empty name', { name: ' \t ' }],
    ['name too long', { name: 'n'.repeat(101) }],
    ['control in name', { name: 'a\u0000b' }],
    ['name not string', { name: 3 }],
    ['contract negative', { contract_minutes: -1 }],
    ['rate zero', { hourly_rate_cents: 0 }],
    ['rate too high', { hourly_rate_cents: 100001 }],
    ['skills null', { skills: null }],
    ['bad skill', { skills: ['Bar'] }],
    ['11 skills', { skills: Array(11).fill('a') }],
    ['bad id', { employee_id: 'é' }],
  ]) {
    test(`INVALID_ARGUMENT: ${name}`, () => {
      const { module } = newStaff();
      assert.deepEqual(hire(module, 'E1', extra), INVALID);
    });
  }

  test('ALREADY_EXISTS even for an inactive employee', () => {
    const { module } = newStaff();
    hire(module, 'E1');
    call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-01-01' });
    assert.deepEqual(hire(module, 'E1'), { ok: false, error: 'ALREADY_EXISTS' });
  });

  test('OUT_OF_RANGE against the current rules; 100 code point names accepted', () => {
    const { module } = newStaff();
    assert.deepEqual(hire(module, 'E1', { contract_minutes: 2881 }), OUT_OF_RANGE);
    assert.equal(hire(module, 'E1', { contract_minutes: 2880, name: '😀'.repeat(100) }).ok, true);
  });
});

describe('staff.update_employee', () => {
  test('replaces supplied fields; skills replace the whole list', () => {
    const { module } = newStaff();
    hire(module, 'E1', { skills: ['a', 'b'] });
    const response = call(module, 'staff.update_employee', {
      org: 'acme',
      employee_id: 'E1',
      skills: ['c', 'c'],
      hourly_rate_cents: 2000,
    });
    assert.deepEqual(response.skills, ['c']);
    assert.equal(response.hourly_rate_cents, 2000);
    assert.equal(response.contract_minutes, 2100);
    assert.equal(response.name, 'Employee E1');
  });

  test('existing shifts are not re-checked when a skill is removed', () => {
    const { module } = newStaff();
    hire(module, 'E1', { skills: ['bar'] });
    shift(module, 'S1', 'E1', '2026-11-02', '08:00', '12:00', { skill: 'bar' });
    call(module, 'staff.update_employee', { org: 'acme', employee_id: 'E1', skills: [] });
    assert.equal(call(module, 'staff.get_employee', { org: 'acme', employee_id: 'E1' }).shift_count, 1);
  });

  test('errors in documented order', () => {
    const { module } = newStaff();
    hire(module, 'E1');
    assert.deepEqual(call(module, 'staff.update_employee', { org: 'acme', employee_id: 'E1' }), INVALID);
    assert.deepEqual(call(module, 'staff.update_employee', { org: 'acme', employee_id: 'E1', name: null }), INVALID);
    assert.deepEqual(call(module, 'staff.update_employee', { org: 'acme', employee_id: 'E9', name: 'x' }), NOT_FOUND);
    assert.deepEqual(call(module, 'staff.update_employee', { org: 'acme', employee_id: 'E1', contract_minutes: 3000 }), OUT_OF_RANGE);
    call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-01-01' });
    assert.deepEqual(call(module, 'staff.update_employee', { org: 'acme', employee_id: 'E1', contract_minutes: 3000 }), FAILED);
  });
});

describe('staff.deactivate / get_employee / list_employees', () => {
  test('deactivate errors and empty removal', () => {
    const { module } = newStaff();
    hire(module, 'E1');
    assert.deepEqual(call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-02-30' }), INVALID);
    assert.deepEqual(call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E9', effective_date: '2026-01-01' }), NOT_FOUND);
    const response = call(module, 'staff.deactivate', { org: 'acme', employee_id: 'E1', effective_date: '2026-01-01' });
    assert.deepEqual(response.removed_shifts, []);
  });

  test('get_employee errors', () => {
    const { module } = newStaff();
    assert.deepEqual(call(module, 'staff.get_employee', { org: 'acme' }), INVALID);
    assert.deepEqual(call(module, 'staff.get_employee', { org: 'acme', employee_id: 'E1' }), NOT_FOUND);
  });

  test('list filters by status and skill, paginates by key', () => {
    const { module } = newStaff();
    for (const id of ['b', 'a', 'C', 'd']) {
      hire(module, id, { skills: id === 'd' ? ['bar'] : [] });
    }
    call(module, 'staff.deactivate', { org: 'acme', employee_id: 'a', effective_date: '2026-01-01' });
    const ids = (response) => response.employees.map((employee) => employee.employee_id);
    assert.deepEqual(ids(call(module, 'staff.list_employees', { org: 'acme' })), ['C', 'a', 'b', 'd']);
    assert.deepEqual(ids(call(module, 'staff.list_employees', { org: 'acme', status: 'inactive' })), ['a']);
    assert.deepEqual(ids(call(module, 'staff.list_employees', { org: 'acme', skill: 'bar' })), ['d']);
    const first = call(module, 'staff.list_employees', { org: 'acme', status: 'active', limit: 2 });
    assert.deepEqual([ids(first), first.next_cursor], [['C', 'b'], 'b']);
    const second = call(module, 'staff.list_employees', { org: 'acme', status: 'active', limit: 2, cursor: 'b' });
    assert.deepEqual([ids(second), second.next_cursor], [['d'], null]);
  });

  for (const [name, args] of [
    ['limit 0', { org: 'acme', limit: 0 }],
    ['limit 101', { org: 'acme', limit: 101 }],
    ['bad status', { org: 'acme', status: 'gone' }],
    ['cursor null', { org: 'acme', cursor: null }],
    ['bad skill', { org: 'acme', skill: 'A' }],
  ]) {
    test(`list_employees INVALID_ARGUMENT: ${name}`, () => {
      assert.deepEqual(call(newStaff().module, 'staff.list_employees', args), INVALID);
    });
  }
});
