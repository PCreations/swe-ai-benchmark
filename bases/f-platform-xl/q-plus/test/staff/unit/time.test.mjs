import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { civilDateOf, dayNumberOf, formatIsoDate, mondayBasedWeekday, parseIsoDate } from '../../../src/modules/staff/time/gregorian.mjs';
import { isoWeekLabel, isoWeekOfDay, mondayOfIsoWeek } from '../../../src/modules/staff/time/iso-weeks.mjs';
import { IsoWeekRef } from '../../../src/modules/staff/time/iso-week-ref.mjs';
import { formatLocalInstant, localMinuteOf, parseEndClock, parseStartClock } from '../../../src/modules/staff/time/local-clock.mjs';
import { isUtcInstant } from '../../../src/modules/staff/time/request-instant.mjs';

describe('gregorian', () => {
  test('round trips and rejections', () => {
    for (const date of ['0001-01-01', '2000-02-29', '2026-11-02', '9999-12-31']) {
      assert.equal(formatIsoDate(parseIsoDate(date)), date);
    }
    for (const date of ['2100-02-29', '2026-06-31', '2026-00-01', '0000-12-31', 20260101]) {
      assert.equal(parseIsoDate(date), null, String(date));
    }
    assert.equal(dayNumberOf(1970, 1, 1), 0);
    assert.deepEqual(civilDateOf(-719162), { year: 1, month: 1, day: 1 });
    assert.equal(mondayBasedWeekday(parseIsoDate('2026-11-02')), 0);
  });
});

describe('ISO weeks', () => {
  test('known week numbers around year boundaries', () => {
    assert.equal(isoWeekLabel(parseIsoDate('2026-01-01')), '2026-W01');
    assert.equal(isoWeekLabel(parseIsoDate('2027-01-03')), '2026-W53');
    assert.equal(isoWeekLabel(parseIsoDate('2021-01-03')), '2020-W53');
    assert.equal(isoWeekLabel(parseIsoDate('2024-12-30')), '2025-W01');
    assert.deepEqual(isoWeekOfDay(parseIsoDate('2026-11-08')), { year: 2026, week: 45 });
  });

  test('existence of a week', () => {
    assert.equal(formatIsoDate(mondayOfIsoWeek('2026-W45')), '2026-11-02');
    assert.equal(formatIsoDate(mondayOfIsoWeek('2025-W01')), '2024-12-30');
    assert.equal(formatIsoDate(mondayOfIsoWeek('0001-W01')), '0001-01-01');
    assert.equal(mondayOfIsoWeek('2025-W53'), null);
    assert.equal(mondayOfIsoWeek('2026-W54'), null);
    assert.equal(mondayOfIsoWeek(202645), null);
  });

  test('week value object', () => {
    const week = new IsoWeekRef('2026-W53');
    assert.equal(week.fromDate, '2026-12-28');
    assert.equal(week.toDate, '2027-01-03');
    assert.equal(week.dayIndex(parseIsoDate('2027-01-03')), 6);
    assert.equal(week.dayIndex(parseIsoDate('2027-01-04')), -1);
    assert.throws(() => new IsoWeekRef('2025-W53'), RangeError);
  });
});

describe('local clock and request instant', () => {
  test('times of day', () => {
    assert.equal(parseStartClock('23:59'), 1439);
    assert.equal(parseStartClock('24:00'), null);
    assert.equal(parseStartClock('12:5'), null);
    assert.equal(parseStartClock(null), null);
    assert.equal(parseEndClock('24:00'), 1440);
    assert.equal(formatLocalInstant(localMinuteOf(parseIsoDate('2026-11-08'), 1440)), '2026-11-09T00:00');
  });

  test('UTC instants', () => {
    assert.equal(isUtcInstant('2026-11-01T08:00:00Z'), true);
    for (const text of ['2026-11-01T08:00:00', '2026-02-30T08:00:00Z', '2026-11-01T24:00:00Z', '2026-11-01T08:00:60Z', undefined]) {
      assert.equal(isUtcInstant(text), false, String(text));
    }
  });
});
