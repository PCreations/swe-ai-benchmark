import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { BusinessCalendar } from '../../../src/modules/support/calendar/business-calendar.mjs';
import { businessDeadline, businessSecondsBetween } from '../../../src/modules/support/calendar/business-clock.mjs';
import { compactIntervals, intervalLength, subtractIntervals } from '../../../src/modules/support/calendar/interval-math.mjs';
import { hasOverlappingRanges, rangesByWeekday, totalWeeklyMinutes } from '../../../src/modules/support/calendar/weekly-ranges.mjs';
import { formatInstant, parseInstant } from '../../../src/modules/support/time/instants.mjs';

const at = (text) => parseInstant(text);
const nineToFive = [0, 1, 2, 3, 4].map((day) => ({ day, start: 540, end: 1020 }));

describe('interval math', () => {
  test('subtracts holes from a window', () => {
    assert.deepEqual(subtractIntervals([0, 100], [[10, 20], [50, 60]]), [[0, 10], [20, 50], [60, 100]]);
    assert.deepEqual(subtractIntervals([0, 100], [[-5, 5], [90, 200]]), [[5, 90]]);
    assert.deepEqual(subtractIntervals([0, 100], [[0, 100]]), []);
    assert.deepEqual(subtractIntervals([10, 20], [[0, 5], [30, 40]]), [[10, 20]]);
  });

  test('lengths and compaction', () => {
    assert.equal(intervalLength([5, 3]), 0);
    assert.deepEqual(compactIntervals([[9, 12], [3, 3], [1, 2]]), [[1, 2], [9, 12]]);
  });
});

describe('weekly ranges', () => {
  test('overlap only on the same weekday', () => {
    assert.equal(hasOverlappingRanges([{ day: 0, start: 0, end: 600 }, { day: 1, start: 0, end: 600 }]), false);
    assert.equal(hasOverlappingRanges([{ day: 0, start: 500, end: 600 }, { day: 0, start: 0, end: 501 }]), true);
    assert.equal(totalWeeklyMinutes(nineToFive), 2400);
    assert.deepEqual(rangesByWeekday([{ day: 6, start: 60, end: 120 }])[6], [[60, 120]]);
  });
});

describe('business calendar windows', () => {
  test('1970-01-01 is a Thursday and offsets shift windows', () => {
    const calendar = new BusinessCalendar({ offsetMinutes: -60, ranges: nineToFive, holidayDates: [] });
    const [first] = calendar.windowsFrom(0);
    assert.deepEqual(first.map(formatInstant), ['1970-01-01T10:00:00Z', '1970-01-01T18:00:00Z']);
  });

  test('the first window is clipped to start', () => {
    const calendar = new BusinessCalendar({ offsetMinutes: 0, ranges: nineToFive, holidayDates: [] });
    const [first] = calendar.windowsFrom(at('2026-11-02T12:00:00Z'));
    assert.deepEqual(first.map(formatInstant), ['2026-11-02T12:00:00Z', '2026-11-02T17:00:00Z']);
  });

  test('holidays are local days', () => {
    const calendar = new BusinessCalendar({ offsetMinutes: 840, ranges: nineToFive, holidayDates: ['2026-11-03'] });
    assert.deepEqual(calendar.windowsOfDay(calendar.localDayOf(at('2026-11-02T12:00:00Z'))), []);
  });
});

describe('business clock', () => {
  const calendar = new BusinessCalendar({ offsetMinutes: 0, ranges: nineToFive, holidayDates: [] });

  test('elapsed ignores nights, weekends and pauses', () => {
    const friday = at('2026-11-06T16:00:00Z');
    const monday = at('2026-11-09T10:00:00Z');
    assert.equal(businessSecondsBetween(calendar, friday, monday, []), 7200);
    assert.equal(businessSecondsBetween(calendar, friday, monday, [[at('2026-11-09T09:30:00Z'), monday]]), 5400);
    assert.equal(businessSecondsBetween(calendar, monday, friday, []), 0);
  });

  test('a target reached at the end of a window yields that end', () => {
    const start = at('2026-11-06T16:00:00Z');
    assert.equal(formatInstant(businessDeadline(calendar, start, 3600, [])), '2026-11-06T17:00:00Z');
    assert.equal(formatInstant(businessDeadline(calendar, start, 3601, [])), '2026-11-09T09:00:01Z');
  });

  test('pauses push the deadline and a zero target is immediate', () => {
    const start = at('2026-11-02T09:00:00Z');
    const pause = [[at('2026-11-02T09:00:00Z'), at('2026-11-02T10:00:00Z')]];
    assert.equal(formatInstant(businessDeadline(calendar, start, 1800, pause)), '2026-11-02T10:30:00Z');
    assert.equal(businessDeadline(calendar, start, 0, []), start);
  });

  test('a calendar without any window never reaches a deadline', () => {
    const empty = new BusinessCalendar({ offsetMinutes: 0, ranges: [], holidayDates: [] });
    const generator = empty.windowsFrom(0);
    assert.equal(generator.next().done, true);
  });
});
