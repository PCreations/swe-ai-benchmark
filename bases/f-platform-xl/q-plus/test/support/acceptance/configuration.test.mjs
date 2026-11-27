import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { ACME_HOURS, newSupport, send } from '../support-harness.mjs';

const INVALID = { ok: false, error: 'INVALID_ARGUMENT' };

describe('support.set_calendar', () => {
  test('replaces offset and ranges, sorted by day then start', () => {
    const { module, tracker } = newSupport();
    const response = send(module, 'support.set_calendar', {
      org: 'o',
      utc_offset_minutes: -720,
      hours: [
        { day: 'sun', start: '00:00', end: '24:00' },
        { day: 'mon', start: '13:00', end: '14:00' },
        { day: 'mon', start: '12:00', end: '13:00' },
      ],
    });
    assert.deepEqual(response.hours, [
      { day: 'mon', start: '12:00', end: '13:00' },
      { day: 'mon', start: '13:00', end: '14:00' },
      { day: 'sun', start: '00:00', end: '24:00' },
    ]);
    assert.equal(response.weekly_minutes, 1560);
    assert.equal(response.utc_offset_minutes, -720);
    assert.equal(tracker.dirty, 1);
  });

  test('keeps holidays and policies', () => {
    const { module } = newSupport();
    send(module, 'support.add_holiday', { org: 'o', date: '2026-12-25', label: 'Noël' });
    send(module, 'support.set_sla_policy', { org: 'o', priority: 'low', first_response_minutes: 15, resolution_minutes: 15 });
    const response = send(module, 'support.set_calendar', { org: 'o', utc_offset_minutes: 0, hours: ACME_HOURS });
    assert.deepEqual(response.holidays, [{ date: '2026-12-25', label: 'Noël' }]);
    assert.deepEqual(response.policies[0], { priority: 'low', first_response_minutes: 15, resolution_minutes: 15 });
  });

  const bad = [
    ['args not an object', []],
    ['null args', null],
    ['unknown field', { org: 'o', utc_offset_minutes: 0, hours: ACME_HOURS, x: 1 }],
    ['missing hours', { org: 'o', utc_offset_minutes: 0 }],
    ['offset too low', { org: 'o', utc_offset_minutes: -721, hours: ACME_HOURS }],
    ['offset too high', { org: 'o', utc_offset_minutes: 841, hours: ACME_HOURS }],
    ['offset not integer', { org: 'o', utc_offset_minutes: 1.5, hours: ACME_HOURS }],
    ['bad org', { org: '-o', utc_offset_minutes: 0, hours: ACME_HOURS }],
    ['hours not array', { org: 'o', utc_offset_minutes: 0, hours: {} }],
    ['range unknown field', { org: 'o', utc_offset_minutes: 0, hours: [{ day: 'mon', start: '09:00', end: '10:00', x: 1 }] }],
    ['range missing end', { org: 'o', utc_offset_minutes: 0, hours: [{ day: 'mon', start: '09:00' }] }],
    ['bad day', { org: 'o', utc_offset_minutes: 0, hours: [{ day: 'Mon', start: '09:00', end: '10:00' }] }],
    ['not a quarter', { org: 'o', utc_offset_minutes: 0, hours: [{ day: 'mon', start: '09:10', end: '10:00' }] }],
    ['start 24:00', { org: 'o', utc_offset_minutes: 0, hours: [{ day: 'mon', start: '24:00', end: '24:00' }] }],
    ['hour 25', { org: 'o', utc_offset_minutes: 0, hours: [{ day: 'mon', start: '09:00', end: '25:00' }] }],
    ['start equals end', { org: 'o', utc_offset_minutes: 0, hours: [{ day: 'mon', start: '09:00', end: '09:00' }] }],
    ['range not object', { org: 'o', utc_offset_minutes: 0, hours: ['mon'] }],
    ['29 ranges', { org: 'o', utc_offset_minutes: 0, hours: Array.from({ length: 29 }, () => ACME_HOURS[0]) }],
  ];
  for (const [name, args] of bad) {
    test(`INVALID_ARGUMENT: ${name}`, () => {
      const { module, tracker } = newSupport();
      assert.deepEqual(send(module, 'support.set_calendar', args), INVALID);
      assert.equal(tracker.dirty, 0);
      assert.deepEqual(module.api.orgs(), []);
    });
  }

  test('CONFLICT: identical ranges overlap, contiguous ones do not', () => {
    const { module } = newSupport();
    const range = { day: 'tue', start: '09:00', end: '10:00' };
    assert.deepEqual(send(module, 'support.set_calendar', { org: 'o', utc_offset_minutes: 0, hours: [range, range] }), {
      ok: false,
      error: 'CONFLICT',
    });
    const contiguous = [range, { day: 'tue', start: '10:00', end: '11:00' }];
    assert.equal(send(module, 'support.set_calendar', { org: 'o', utc_offset_minutes: 0, hours: contiguous }).ok, true);
  });

  test('FAILED_PRECONDITION: empty hours, nothing recorded', () => {
    const { module } = newSupport();
    const response = send(module, 'support.set_calendar', { org: 'o', utc_offset_minutes: 0, hours: [] });
    assert.deepEqual(response, { ok: false, error: 'FAILED_PRECONDITION' });
    assert.deepEqual(module.api.orgs(), []);
  });
});

describe('support.add_holiday / remove_holiday', () => {
  test('label defaults to empty and counts are reported', () => {
    const { module } = newSupport();
    assert.deepEqual(send(module, 'support.add_holiday', { org: 'o', date: '2026-01-01' }), {
      ok: true,
      date: '2026-01-01',
      label: '',
      holiday_count: 1,
    });
    assert.deepEqual(send(module, 'support.remove_holiday', { org: 'o', date: '2026-01-01' }), {
      ok: true,
      date: '2026-01-01',
      holiday_count: 0,
    });
  });

  for (const [name, args] of [
    ['invalid date', { org: 'o', date: '2026-02-29' }],
    ['year zero', { org: 'o', date: '0000-01-01' }],
    ['label null', { org: 'o', date: '2026-01-01', label: null }],
    ['label too long', { org: 'o', date: '2026-01-01', label: 'x'.repeat(101) }],
    ['label control char', { org: 'o', date: '2026-01-01', label: 'a\u0007b' }],
    ['date not string', { org: 'o', date: 20260101 }],
  ]) {
    test(`add_holiday INVALID_ARGUMENT: ${name}`, () => {
      const { module } = newSupport();
      assert.deepEqual(send(module, 'support.add_holiday', args), INVALID);
    });
  }

  test('add_holiday ALREADY_EXISTS', () => {
    const { module } = newSupport();
    send(module, 'support.add_holiday', { org: 'o', date: '2026-01-01' });
    assert.deepEqual(send(module, 'support.add_holiday', { org: 'o', date: '2026-01-01', label: 'x' }), {
      ok: false,
      error: 'ALREADY_EXISTS',
    });
  });

  test('add_holiday RESOURCE_EXHAUSTED at the 101st holiday', () => {
    const { module } = newSupport();
    for (let day = 0; day < 100; day += 1) {
      const date = `2027-${String(1 + Math.floor(day / 28)).padStart(2, '0')}-${String(1 + (day % 28)).padStart(2, '0')}`;
      assert.equal(send(module, 'support.add_holiday', { org: 'o', date }).ok, true, date);
    }
    assert.deepEqual(send(module, 'support.add_holiday', { org: 'o', date: '2028-01-01' }), {
      ok: false,
      error: 'RESOURCE_EXHAUSTED',
    });
  });

  test('remove_holiday INVALID_ARGUMENT and NOT_FOUND', () => {
    const { module } = newSupport();
    assert.deepEqual(send(module, 'support.remove_holiday', { org: 'o' }), INVALID);
    assert.deepEqual(send(module, 'support.remove_holiday', { org: 'o', date: '2026-01-01', label: '' }), INVALID);
    assert.deepEqual(send(module, 'support.remove_holiday', { org: 'o', date: '2026-01-01' }), {
      ok: false,
      error: 'NOT_FOUND',
    });
  });
});

describe('support.set_sla_policy / get_calendar', () => {
  test('policy accepts equal targets and bounds', () => {
    const { module } = newSupport();
    const args = { org: 'o', priority: 'urgent', first_response_minutes: 60000, resolution_minutes: 60000 };
    assert.deepEqual(send(module, 'support.set_sla_policy', args), {
      ok: true,
      priority: 'urgent',
      first_response_minutes: 60000,
      resolution_minutes: 60000,
    });
  });

  for (const [name, args] of [
    ['below 15', { org: 'o', priority: 'low', first_response_minutes: 14, resolution_minutes: 20 }],
    ['above 60000', { org: 'o', priority: 'low', first_response_minutes: 20, resolution_minutes: 60001 }],
    ['unknown priority', { org: 'o', priority: 'critical', first_response_minutes: 20, resolution_minutes: 20 }],
    ['first > resolution', { org: 'o', priority: 'low', first_response_minutes: 21, resolution_minutes: 20 }],
    ['missing resolution', { org: 'o', priority: 'low', first_response_minutes: 21 }],
    ['string minutes', { org: 'o', priority: 'low', first_response_minutes: '20', resolution_minutes: 20 }],
  ]) {
    test(`set_sla_policy INVALID_ARGUMENT: ${name}`, () => {
      const { module } = newSupport();
      assert.deepEqual(send(module, 'support.set_sla_policy', args), INVALID);
    });
  }

  test('get_calendar of an unknown org gives defaults without recording it', () => {
    const { module, tracker } = newSupport();
    const response = send(module, 'support.get_calendar', { org: 'nobody' });
    assert.equal(response.ok, true);
    assert.equal(response.utc_offset_minutes, 0);
    assert.equal(response.weekly_minutes, 2400);
    assert.equal(response.hours.length, 5);
    assert.deepEqual(response.hours[0], { day: 'mon', start: '09:00', end: '17:00' });
    assert.equal(response.policies.length, 4);
    assert.deepEqual(module.api.orgs(), []);
    assert.equal(tracker.dirty, 0);
  });

  test('get_calendar INVALID_ARGUMENT', () => {
    const { module } = newSupport();
    assert.deepEqual(send(module, 'support.get_calendar', { org: 'o', hours: [] }), INVALID);
    assert.deepEqual(send(module, 'support.get_calendar', 'o'), INVALID);
  });
});
