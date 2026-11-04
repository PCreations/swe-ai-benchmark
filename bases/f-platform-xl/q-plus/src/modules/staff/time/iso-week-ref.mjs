/**
 * Value object for an existing ISO week, built from a validated
 * `'AAAA-Www'` label.
 */

import { formatIsoDate } from './gregorian.mjs';
import { mondayOfIsoWeek } from './iso-weeks.mjs';

/** Number of days in a week. */
export const DAYS_PER_WEEK = 7;

/** An ISO week: its label and its Monday..Sunday day numbers. */
export class IsoWeekRef {
  /**
   * @param {string} label an existing ISO week (validated beforehand)
   */
  constructor(label) {
    const monday = mondayOfIsoWeek(label);
    if (monday === null) {
      throw new RangeError(`not an existing ISO week: ${label}`);
    }
    this.label = label;
    this.monday = monday;
  }

  /** Day number of the Sunday. */
  get sunday() {
    return this.monday + DAYS_PER_WEEK - 1;
  }

  /** Date of the Monday, `'AAAA-MM-JJ'`. */
  get fromDate() {
    return formatIsoDate(this.monday);
  }

  /** Date of the Sunday, `'AAAA-MM-JJ'`. */
  get toDate() {
    return formatIsoDate(this.sunday);
  }

  /**
   * Index of a day within the week (Monday = 0), or -1 outside it.
   * @param {number} dayNumber
   * @returns {number}
   */
  dayIndex(dayNumber) {
    const index = dayNumber - this.monday;
    return index >= 0 && index < DAYS_PER_WEEK ? index : -1;
  }
}
