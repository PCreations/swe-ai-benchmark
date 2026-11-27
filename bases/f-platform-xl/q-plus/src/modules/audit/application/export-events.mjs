/**
 * `audit.export` (§6.6).
 */
import { auditResourceExhausted } from '../errors/audit-error.mjs';
import { MAX_EXPORTED_EVENTS } from '../domain/audit-limits.mjs';
import { exportResponse } from '../format/audit-responses.mjs';
import { renderEventsCsv } from '../format/csv-events.mjs';
import { renderEventsJsonl } from '../format/jsonl-events.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { EXPORT_EVENTS_SCHEMA } from '../validation/schemas/chain-schemas.mjs';
import { ensureSeqRange } from './range-guards.mjs';

/** Renderer of each export format. */
const EVENT_RENDERERS = Object.freeze({ jsonl: renderEventsJsonl, csv: renderEventsCsv });

/**
 * Retained events whose seq lies in the inclusive range (purged seqs are simply absent).
 * @param {OrganizationLog} log
 * @param {{from_seq: number, to_seq: number}} range
 * @returns {AuditEvent[]}
 */
export function selectEventsBySeq(log, range) {
  return log.events.filter((event) => event.seq >= range.from_seq && event.seq <= range.to_seq);
}

/**
 * Exports retained events as JSONL or CSV.
 * @param {AuditStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function exportEventsService(store, args) {
  const parsed = parseAuditArguments(args, EXPORT_EVENTS_SCHEMA);
  ensureSeqRange(parsed);
  const events = selectEventsBySeq(store.read(parsed.org), parsed);
  if (events.length > MAX_EXPORTED_EVENTS) {
    throw auditResourceExhausted('export exceeds 500 events');
  }
  return exportResponse(parsed.format, events, EVENT_RENDERERS[parsed.format](events));
}
