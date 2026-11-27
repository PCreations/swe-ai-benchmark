/**
 * CSV export of events (§6.6 `csv`): `,` separator, `\r\n` after every row, exact header; fields
 * containing `,`, `"`, CR or LF are quoted with doubled quotes; `data` is its canonical form.
 */
import { canonicalize } from '../chain/canonical-json.mjs';

/** Exact header row. */
export const AUDIT_CSV_HEADER = 'seq,at,actor,action,severity,target_type,target_id,event_id,data,prev_hash,hash';

/** Characters that force quoting. */
const CSV_SPECIAL = /[",\r\n]/;

/**
 * Quotes a field when needed.
 * @param {string} field
 * @returns {string}
 */
export function quoteAuditCsvField(field) {
  return CSV_SPECIAL.test(field) ? `"${field.replaceAll('"', '""')}"` : field;
}

/**
 * One CSV row.
 * @param {AuditEvent} event
 * @returns {string}
 */
export function auditCsvRow(event) {
  return [
    String(event.seq),
    event.at,
    event.actor,
    event.action,
    event.severity,
    event.target_type,
    event.target_id,
    event.event_id ?? '',
    canonicalize(event.data),
    event.prev_hash,
    event.hash,
  ].map((field) => quoteAuditCsvField(field)).join(',');
}

/**
 * Whole CSV content (the header alone when empty).
 * @param {AuditEvent[]} events
 * @returns {string}
 */
export function renderEventsCsv(events) {
  return [AUDIT_CSV_HEADER, ...events.map((event) => auditCsvRow(event))].map((row) => `${row}\r\n`).join('');
}
