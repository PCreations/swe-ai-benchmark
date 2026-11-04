import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { civilFromDays, daysFromCivil, daysInMonth, isLeapYear } from '../../../src/modules/reports/time/calendar.mjs';
import { addDaysToDate, dateToDayNumber, weekdayMondayZero } from '../../../src/modules/reports/time/day-arithmetic.mjs';
import { instantToSeconds, secondsToInstant } from '../../../src/modules/reports/time/instant.mjs';
import { isExistingIsoWeek, isoWeekOfDate, mondayOfIsoWeek, monthOfIsoWeek, weekSpanLength } from '../../../src/modules/reports/time/iso-week.mjs';
import { addMonthsClamped, enumerateMonths, lastDayOfMonth, monthSpanLength, shiftMonth } from '../../../src/modules/reports/time/month-arithmetic.mjs';

describe('calendar arithmetic', () => {
  it('knows leap years and month lengths', () => {
    assert.equal(isLeapYear(2000), true);
    assert.equal(isLeapYear(2100), false);
    assert.equal(isLeapYear(2024), true);
    assert.deepEqual([2, 4, 12].map((month) => daysInMonth(2026, month)), [28, 30, 31]);
    assert.equal(daysInMonth(2024, 2), 29);
  });

  it('round-trips day numbers', () => {
    assert.equal(daysFromCivil(1970, 1, 1), 0);
    assert.equal(dateToDayNumber('2000-03-01'), 11017);
    for (const day of [-1, 0, 59, 11016, 20000, 47482]) {
      const parts = civilFromDays(day);
      assert.equal(daysFromCivil(parts.year, parts.month, parts.day), day);
    }
    assert.equal(addDaysToDate('2026-03-01', -1), '2026-02-28');
    assert.equal(weekdayMondayZero(dateToDayNumber('2026-11-16')), 0);
    assert.equal(weekdayMondayZero(dateToDayNumber('1969-12-28')), 6);
  });

  it('round-trips instants', () => {
    const at = '2026-11-15T12:34:56Z';
    assert.equal(secondsToInstant(instantToSeconds(at)), at);
  });
});

describe('months', () => {
  it('shifts, measures and enumerates months', () => {
    assert.equal(shiftMonth('2026-01', -1), '2025-12');
    assert.equal(shiftMonth('2026-11', -11), '2025-12');
    assert.equal(monthSpanLength('2024-11', '2026-11'), 25);
    assert.deepEqual(enumerateMonths('2025-12', '2026-02'), ['2025-12', '2026-01', '2026-02']);
    assert.equal(lastDayOfMonth('2024-02'), '2024-02-29');
  });

  it('applies ajout_mois (inventory §2.6)', () => {
    assert.equal(addMonthsClamped('2024-01-31', 1), '2024-02-29');
    assert.equal(addMonthsClamped('2025-01-31', 1), '2025-02-28');
    assert.equal(addMonthsClamped('2025-03-15', 12), '2026-03-15');
  });
});

describe('ISO weeks (staff §2.5)', () => {
  it('computes the week of a date', () => {
    assert.equal(isoWeekOfDate('2026-11-15'), '2026-W46');
    assert.equal(isoWeekOfDate('2027-01-01'), '2026-W53');
    assert.equal(isoWeekOfDate('2024-12-30'), '2025-W01');
  });

  it('knows which weeks exist', () => {
    assert.equal(isExistingIsoWeek('2026-W53'), true);
    assert.equal(isExistingIsoWeek('2025-W53'), false);
    assert.equal(isExistingIsoWeek('2026-W00'), false);
    assert.equal(mondayOfIsoWeek('2026-W01'), '2025-12-29');
  });

  it('measures intervals and gives the month of the Thursday', () => {
    assert.equal(weekSpanLength('2026-W44', '2026-W46'), 3);
    assert.equal(weekSpanLength('2025-W52', '2026-W01'), 2);
    assert.equal(monthOfIsoWeek('2026-W44'), '2026-10');
    assert.equal(monthOfIsoWeek('2026-W45'), '2026-11');
  });
});
