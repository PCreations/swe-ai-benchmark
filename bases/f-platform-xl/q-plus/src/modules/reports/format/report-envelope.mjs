import { renderCsvDocument } from './csv-document.mjs';
import { sliceReportPage } from './pagination.mjs';

/**
 * Common response shapes of a report (doc §2.8).
 *
 * @typedef {object} ReportResult
 * @property {object[]} rows every detail row, sorted
 * @property {Record<string, unknown>} sections report-specific subtotals (e.g. by_method)
 * @property {object} totals
 */

/** Fields shared by the JSON and CSV envelopes. */
export function envelopeHead(reportName, at, params, format, rowCount) {
  return { ok: true, report: reportName, generated_at: at, params, format, row_count: rowCount };
}

/**
 * JSON envelope: page of rows, next cursor, sections and totals.
 * @param {{ name: string, paginated: boolean }} descriptor
 */
export function buildJsonEnvelope(descriptor, call, params, result, at) {
  const head = envelopeHead(descriptor.name, at, params, 'json', result.rows.length);
  const paging = descriptor.paginated
    ? sliceReportPage(result.rows, call.cursor, call.limit)
    : { page: result.rows, nextCursor: null };
  return { ...head, rows: paging.page, next_cursor: paging.nextCursor, ...result.sections, totals: result.totals };
}

/**
 * CSV envelope: the whole report as CSV text.
 * @param {{ name: string, csvHeader: (params: object) => string[], csvRecords: Function }} descriptor
 */
export function buildCsvEnvelope(descriptor, params, result, at) {
  const head = envelopeHead(descriptor.name, at, params, 'csv', result.rows.length);
  const csv = renderCsvDocument(descriptor.csvHeader(params), descriptor.csvRecords(result, params));
  return { ...head, csv };
}
