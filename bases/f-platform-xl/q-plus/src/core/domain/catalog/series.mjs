/**
 * Série hebdomadaire de créneaux (P9.R5) et ses exceptions (P5.R2, P5.R3).
 *
 * Une série garde la liste de ses occurrences (date locale, slot_id) dans
 * l'ordre chronologique ; une occurrence exceptée n'est plus COURANTE.
 */

/**
 * @typedef {object} OccurrenceRecord
 * @property {string} date date locale 'AAAA-MM-JJ'
 * @property {string} slotId '<series_id>@<date>'
 */

/**
 * @typedef {object} SeriesRecord
 * @property {string} seriesId
 * @property {OccurrenceRecord[]} occurrences ordre chronologique
 * @property {string[]} exceptedDates dates retirées par add_exception
 */

/**
 * Identifiant de créneau d'une occurrence : '<series_id>@<AAAA-MM-JJ>'.
 * @param {string} seriesId
 * @param {string} date
 */
export function occurrenceSlotId(seriesId, date) {
  return `${seriesId}@${date}`
}

/**
 * Nouvelle série et ses occurrences.
 * @param {string} seriesId
 * @param {string[]} dates dates locales, ordre chronologique
 * @returns {SeriesRecord}
 */
export function createSeriesRecord(seriesId, dates) {
  return {
    seriesId,
    occurrences: dates.map((date) => ({ date, slotId: occurrenceSlotId(seriesId, date) })),
    exceptedDates: [],
  }
}

/**
 * Occurrences courantes (exceptions exclues), ordre chronologique.
 * @param {SeriesRecord} series
 * @returns {OccurrenceRecord[]}
 */
export function currentOccurrences(series) {
  return series.occurrences.filter((occurrence) => !series.exceptedDates.includes(occurrence.date))
}

/**
 * Occurrence COURANTE à cette date, ou undefined (jour différent, hors
 * bornes, déjà exceptée, ou date mal formée).
 * @param {SeriesRecord} series
 * @param {unknown} date
 */
export function findCurrentOccurrence(series, date) {
  return currentOccurrences(series).find((occurrence) => occurrence.date === date)
}

/**
 * Enregistre l'exception d'une date.
 * @param {SeriesRecord} series
 * @param {string} date
 */
export function exceptOccurrence(series, date) {
  series.exceptedDates.push(date)
}
