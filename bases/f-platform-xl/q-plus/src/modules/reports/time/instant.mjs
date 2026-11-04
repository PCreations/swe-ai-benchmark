import { padNumber } from './calendar.mjs';
import { dateToDayNumber, dayNumberToDate } from './day-arithmetic.mjs';

/** Instants 'AAAA-MM-JJTHH:MM:SSZ' (UTC). `request.at` is the only clock. */

/** Seconds in one day. */
export const SECONDS_PER_DAY = 86400;

/** `today`: the first 10 characters of an instant. */
export function dateOfInstant(at) {
  return at.slice(0, 10);
}

/** `month`: the first 7 characters of an instant. */
export function monthOfInstant(at) {
  return at.slice(0, 7);
}

/** Time of day of an instant, 'HH:MM:SS'. */
export function timeOfInstant(at) {
  return at.slice(11, 19);
}

/**
 * Builds an instant from a date and a time of day.
 * @param {string} time 'HH:MM:SS'
 */
export function joinDateAndTime(date, time) {
  return `${date}T${time}Z`;
}

/** Seconds since 1970-01-01T00:00:00Z. */
export function instantToSeconds(at) {
  const hours = Number(at.slice(11, 13));
  const minutes = Number(at.slice(14, 16));
  const seconds = Number(at.slice(17, 19));
  return dateToDayNumber(dateOfInstant(at)) * SECONDS_PER_DAY + hours * 3600 + minutes * 60 + seconds;
}

/** Inverse of instantToSeconds. */
export function secondsToInstant(total) {
  const dayNumber = Math.floor(total / SECONDS_PER_DAY);
  const rest = total - dayNumber * SECONDS_PER_DAY;
  const hours = Math.floor(rest / 3600);
  const minutes = Math.floor((rest - hours * 3600) / 60);
  const seconds = rest - hours * 3600 - minutes * 60;
  const time = `${padNumber(hours, 2)}:${padNumber(minutes, 2)}:${padNumber(seconds, 2)}`;
  return joinDateAndTime(dayNumberToDate(dayNumber), time);
}
