/**
 * Working calendar of one organisation (§5.1): fixed UTC offset, weekly ranges
 * and holidays. Produces the chronological sequence of working windows in UTC
 * seconds.
 */

import { SECONDS_PER_DAY, parseCivilDate } from '../time/civil-calendar.mjs';
import { weekdayIndexOfDay } from '../time/day-clock.mjs';
import { rangesByWeekday } from './weekly-ranges.mjs';

/**
 * Upper bound of the number of local days scanned, as a safety net: well
 * beyond any reachable SLA target, so it never changes a documented result.
 */
export const MAX_SCANNED_DAYS = 400 * 366;

/** Business calendar of an organisation. */
export class BusinessCalendar {
  /**
   * @param {object} settings
   * @param {number} settings.offsetMinutes local = UTC + offset
   * @param {WorkingRange[]} settings.ranges
   * @param {string[]} settings.holidayDates local dates `'AAAA-MM-JJ'`
   */
  constructor({ offsetMinutes, ranges, holidayDates }) {
    this.offsetSeconds = offsetMinutes * 60;
    this.weekdayRanges = rangesByWeekday(ranges);
    this.holidayDays = new Set(holidayDates.map(parseCivilDate));
  }

  /**
   * Local day number of an instant.
   * @param {number} seconds
   * @returns {number}
   */
  localDayOf(seconds) {
    return Math.floor((seconds + this.offsetSeconds) / SECONDS_PER_DAY);
  }

  /**
   * Working windows of a local day, in UTC seconds (none on a holiday).
   * @param {number} dayNumber
   * @returns {Array<[number, number]>}
   */
  windowsOfDay(dayNumber) {
    if (this.holidayDays.has(dayNumber)) {
      return [];
    }
    const base = dayNumber * SECONDS_PER_DAY - this.offsetSeconds;
    return this.weekdayRanges[weekdayIndexOfDay(dayNumber)].map(([start, end]) => [base + start * 60, base + end * 60]);
  }

  /**
   * `plages(t)`: the working windows ending after `t`, in chronological
   * order, the first one clipped to start at `t` at the earliest.
   * @param {number} from epoch seconds
   * @returns {Generator<[number, number]>}
   */
  *windowsFrom(from) {
    const firstDay = this.localDayOf(from);
    for (let day = firstDay; day < firstDay + MAX_SCANNED_DAYS; day += 1) {
      for (const [start, end] of this.windowsOfDay(day)) {
        if (end > from) {
          yield [Math.max(start, from), end];
        }
      }
    }
  }
}
