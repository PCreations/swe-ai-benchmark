/**
 * Journal entry records (§3.2) and their life cycle: draft, posted, reversed.
 */
import { createLineRecord, invertLine } from './entry-line.mjs';
import { periodOfDate } from './periods.mjs';

/** Status of a draft entry. */
export const DRAFT_STATUS = 'draft';

/** Status of a posted entry. */
export const POSTED_STATUS = 'posted';

/**
 * @typedef {object} EntryRecord
 * @property {string} entry_id
 * @property {'draft'|'posted'} status
 * @property {number|null} number
 * @property {string} date
 * @property {string} memo
 * @property {LineRecord[]} lines
 * @property {string} created_at
 * @property {string} updated_at
 * @property {string|null} posted_at
 * @property {string|null} reverses
 * @property {string|null} reversed_by
 */

/**
 * Builds a new draft (§4.4).
 * @param {{entryId: string, date: string, memo: string, lines: object[]}} input
 * @param {string} at
 * @returns {EntryRecord}
 */
export function createDraftRecord(input, at) {
  return {
    entry_id: input.entryId,
    status: DRAFT_STATUS,
    number: null,
    date: input.date,
    memo: input.memo,
    lines: input.lines.map((line) => createLineRecord(line)),
    created_at: at,
    updated_at: at,
    posted_at: null,
    reverses: null,
    reversed_by: null,
  };
}

/**
 * Builds the draft form of the reversal of a posted entry (§4.8): same lines, sides inverted.
 * @param {EntryRecord} original
 * @param {{reversalId: string, date: string, memo: string}} input
 * @param {string} at
 * @returns {EntryRecord}
 */
export function createReversalDraft(original, input, at) {
  const draft = createDraftRecord(
    { entryId: input.reversalId, date: input.date, memo: input.memo, lines: [] },
    at,
  );
  draft.lines = original.lines.map((line) => invertLine(line));
  draft.reverses = original.entry_id;
  return draft;
}

/**
 * @param {EntryRecord} entry
 * @returns {boolean}
 */
export function isDraftEntry(entry) {
  return entry.status === DRAFT_STATUS;
}

/**
 * @param {EntryRecord} entry
 * @returns {boolean}
 */
export function isPostedEntry(entry) {
  return entry.status === POSTED_STATUS;
}

/**
 * @param {EntryRecord} entry
 * @returns {string}
 */
export function periodOfEntry(entry) {
  return periodOfDate(entry.date);
}

/**
 * Marks an entry as posted with its number (§3.4-3).
 * @param {EntryRecord} entry mutated in place
 * @param {number} number
 * @param {string} at
 */
export function markEntryPosted(entry, number, at) {
  entry.status = POSTED_STATUS;
  entry.number = number;
  entry.posted_at = at;
  entry.updated_at = at;
}

/**
 * Replaces the provided fields of a draft; `updated_at` is always touched (§4.5).
 * @param {EntryRecord} entry mutated in place
 * @param {{date?: string, memo?: string, lines?: object[]}} changes
 * @param {string} at
 */
export function applyDraftChanges(entry, changes, at) {
  if (changes.date !== undefined) {
    entry.date = changes.date;
  }
  if (changes.memo !== undefined) {
    entry.memo = changes.memo;
  }
  if (changes.lines !== undefined) {
    entry.lines = changes.lines.map((line) => createLineRecord(line));
  }
  entry.updated_at = at;
}

/**
 * Records on the original entry that it has been reversed (§4.8).
 * @param {EntryRecord} original mutated in place
 * @param {string} reversalId
 * @param {string} at
 */
export function linkReversal(original, reversalId, at) {
  original.reversed_by = reversalId;
  original.updated_at = at;
}
