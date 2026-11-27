// Unitaires : calendrier, instants, dates, heures murales et fuseaux (P9.R2).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { civilFromDayNumber, dayNumberFromCivil, daysInMonth, isLeapYear, isoWeekdayOfDayNumber, lastSundayOfMonth } from '../../../src/core/time/civil-calendar.mjs'
import { instantToSeconds, isUtcInstant, secondsToInstant } from '../../../src/core/time/utc-instant.mjs'
import { dateToDayNumber, dayNumberToDate, dayNumbersOnWeekday, isCalendarDate, isoWeekdayOfDate } from '../../../src/core/time/local-date.mjs'
import { isTimeOfDay, timeOfDayToSeconds } from '../../../src/core/time/time-of-day.mjs'
import { formatUtcOffset } from '../../../src/core/time/offset-format.mjs'
import { isSupportedTimezone, parisSummerBounds, utcOffsetAt } from '../../../src/core/time/zone-rules.mjs'
import { formatLocalInstant, instantToWallSeconds, wallSecondsToInstant } from '../../../src/core/time/zone-conversion.mjs'

const wall = (text) => instantToSeconds(`${text}Z`)

test('calendrier : aller-retour jour <-> date civile sur plusieurs siècles', () => {
  for (let day = -800000; day <= 800000; day += 997) {
    const { year, month, day: dom } = civilFromDayNumber(day)
    assert.equal(dayNumberFromCivil(year, month, dom), day)
  }
  assert.equal(dayNumberFromCivil(1970, 1, 1), 0)
  assert.equal(dayNumberFromCivil(2000, 3, 1), 11017)
})

test('calendrier : bissextiles, longueurs de mois, jour ISO, dernier dimanche', () => {
  assert.deepEqual([isLeapYear(2000), isLeapYear(1900), isLeapYear(2048), isLeapYear(2047)], [true, false, true, false])
  assert.deepEqual([daysInMonth(2048, 2), daysInMonth(2047, 2), daysInMonth(2047, 4)], [29, 28, 30])
  assert.equal(isoWeekdayOfDayNumber(0), 4)
  assert.equal(isoWeekdayOfDayNumber(-1), 3)
  assert.equal(dayNumberToDate(lastSundayOfMonth(2031, 3)), '2031-03-30')
  assert.equal(dayNumberToDate(lastSundayOfMonth(2031, 10)), '2031-10-26')
})

test('instants : forme et valeur', () => {
  assert.equal(isUtcInstant('2047-01-20T17:00:00Z'), true)
  for (const bad of ['2047-01-20T17:00:00', '2047-1-20T17:00:00Z', '2047-02-29T00:00:00Z', '2047-01-20T24:00:00Z', '2047-01-20T23:60:00Z', '2047-01-20T23:00:60Z', 5, null]) {
    assert.equal(isUtcInstant(bad), false, String(bad))
  }
  assert.equal(secondsToInstant(instantToSeconds('2048-02-29T23:59:59Z')), '2048-02-29T23:59:59Z')
  assert.equal(secondsToInstant(-1), '1969-12-31T23:59:59Z')
})

test('dates locales et heures du jour', () => {
  assert.equal(isCalendarDate('2048-02-29'), true)
  assert.equal(isCalendarDate('2047-02-29'), false)
  assert.equal(isCalendarDate('2047-13-01'), false)
  assert.equal(isCalendarDate(20470101), false)
  assert.equal(isoWeekdayOfDate('2047-02-06'), 3)
  assert.deepEqual(dayNumbersOnWeekday(dateToDayNumber('2047-02-01'), dateToDayNumber('2047-02-14'), 3).map(dayNumberToDate), ['2047-02-06', '2047-02-13'])
  assert.deepEqual(dayNumbersOnWeekday(dateToDayNumber('2047-02-07'), dateToDayNumber('2047-02-11'), 3), [])
  assert.deepEqual([isTimeOfDay('00:00'), isTimeOfDay('23:59'), isTimeOfDay('24:00'), isTimeOfDay('12:60'), isTimeOfDay('1:00')], [true, true, false, false, false])
  assert.equal(timeOfDayToSeconds('18:30'), 66600)
})

test('fuseaux admis et décalages', () => {
  assert.equal(isSupportedTimezone('UTC'), true)
  assert.equal(isSupportedTimezone('Europe/Paris'), true)
  assert.equal(isSupportedTimezone('Europe/London'), false)
  assert.deepEqual(parisSummerBounds(2031), { start: instantToSeconds('2031-03-30T01:00:00Z'), end: instantToSeconds('2031-10-26T01:00:00Z') })
  assert.equal(utcOffsetAt('Europe/Paris', instantToSeconds('2031-03-30T00:59:59Z')), 3600)
  assert.equal(utcOffsetAt('Europe/Paris', instantToSeconds('2031-03-30T01:00:00Z')), 7200)
  assert.equal(utcOffsetAt('Europe/Paris', instantToSeconds('2031-10-26T00:59:59Z')), 7200)
  assert.equal(utcOffsetAt('Europe/Paris', instantToSeconds('2031-10-26T01:00:00Z')), 3600)
  assert.equal(utcOffsetAt('UTC', instantToSeconds('2031-07-01T00:00:00Z')), 0)
  assert.deepEqual([formatUtcOffset(7200), formatUtcOffset(0), formatUtcOffset(-5400)], ['+02:00', '+00:00', '-01:30'])
})

test('heure murale -> instant : inexistante lue à +01:00, ambiguë = première occurrence', () => {
  const paris = 'Europe/Paris'
  assert.equal(secondsToInstant(wallSecondsToInstant(paris, wall('2031-03-30T02:30:00'))), '2031-03-30T01:30:00Z')
  assert.equal(secondsToInstant(wallSecondsToInstant(paris, wall('2031-03-30T01:59:59'))), '2031-03-30T00:59:59Z')
  assert.equal(secondsToInstant(wallSecondsToInstant(paris, wall('2031-03-30T03:00:00'))), '2031-03-30T01:00:00Z')
  assert.equal(secondsToInstant(wallSecondsToInstant(paris, wall('2031-10-26T02:30:00'))), '2031-10-26T00:30:00Z')
  assert.equal(secondsToInstant(wallSecondsToInstant(paris, wall('2031-10-26T03:00:00'))), '2031-10-26T02:00:00Z')
  assert.equal(secondsToInstant(wallSecondsToInstant('UTC', wall('2031-10-26T02:30:00'))), '2031-10-26T02:30:00Z')
})

test('instant -> heure locale', () => {
  const at = instantToSeconds('2047-04-15T17:00:00Z')
  assert.equal(formatLocalInstant('Europe/Paris', at), '2047-04-15T19:00:00+02:00')
  assert.equal(formatLocalInstant('UTC', at), '2047-04-15T17:00:00+00:00')
  assert.equal(instantToWallSeconds('Europe/Paris', at) - at, 7200)
})
