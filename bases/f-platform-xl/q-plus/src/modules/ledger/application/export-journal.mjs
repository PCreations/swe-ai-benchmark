/**
 * `ledger.export` (§4.15).
 */
import { resourceExhausted } from '../errors/ledger-error.mjs';
import { MAX_EXPORT_LINES } from '../domain/limits.mjs';
import { renderCsvJournal } from '../format/csv-journal.mjs';
import { renderFixedJournal } from '../format/fixed-journal.mjs';
import { renderJsonJournal } from '../format/json-journal.mjs';
import { selectJournal } from '../format/journal-selection.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { EXPORT_SCHEMA } from '../validation/schemas/report-schemas.mjs';
import { ensureOrderedBounds } from './entry-guards.mjs';

/** Renderer of each export format. */
const JOURNAL_RENDERERS = Object.freeze({
  csv: renderCsvJournal,
  fixed: renderFixedJournal,
  json: renderJsonJournal,
});

/**
 * Renders a journal selection in the requested format.
 * @param {string} format
 * @param {JournalSelection} selection
 * @returns {string}
 */
export function renderJournal(format, selection) {
  return JOURNAL_RENDERERS[format](selection);
}

/**
 * Exports the posted journal between two dates.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function exportJournalService(store, args) {
  const input = parseArguments(args, EXPORT_SCHEMA);
  ensureOrderedBounds(input.from, input.to);
  const selection = selectJournal(store.read(input.org), input);
  if (selection.lineCount > MAX_EXPORT_LINES) {
    throw resourceExhausted('export exceeds 5000 lines');
  }
  return {
    ok: true,
    format: input.format,
    entry_count: selection.entryCount,
    line_count: selection.lineCount,
    debit_total: selection.debitTotal,
    credit_total: selection.creditTotal,
    content: renderJournal(input.format, selection),
  };
}
