/**
 * Flattened view of the posted lines of an organisation, the common input of the reports
 * (trial balance, account ledger, read API).
 */
import { chainComparators, compareCodePoints, compareIntegers } from './compare.mjs';
import { postedEntriesOf } from './organization.mjs';
import { periodOfDate } from './periods.mjs';

/**
 * @typedef {object} PostedLine
 * @property {string} date
 * @property {string} period
 * @property {number} number
 * @property {string} entry_id
 * @property {string} memo
 * @property {number} line 1-based position in the entry
 * @property {string} account
 * @property {'debit'|'credit'} side
 * @property {number} amount
 * @property {string} label
 */

/** Order of posted lines: date, then entry number, then line number. */
export const comparePostedLines = chainComparators(
  (a, b) => compareCodePoints(a.date, b.date),
  (a, b) => compareIntegers(a.number, b.number),
  (a, b) => compareIntegers(a.line, b.line),
);

/**
 * Flattens one posted entry.
 * @param {EntryRecord} entry
 * @returns {PostedLine[]}
 */
export function flattenEntryLines(entry) {
  return entry.lines.map((line, index) => ({
    date: entry.date,
    period: periodOfDate(entry.date),
    number: entry.number,
    entry_id: entry.entry_id,
    memo: entry.memo,
    line: index + 1,
    account: line.account,
    side: line.side,
    amount: line.amount,
    label: line.label,
  }));
}

/**
 * Every posted line of an organisation, sorted by date, number, line.
 * @param {OrganizationState} organization
 * @returns {PostedLine[]}
 */
export function collectPostedLines(organization) {
  return postedEntriesOf(organization).flatMap((entry) => flattenEntryLines(entry)).sort(comparePostedLines);
}

/**
 * Posted lines of one account, sorted.
 * @param {OrganizationState} organization
 * @param {string} code
 * @returns {PostedLine[]}
 */
export function collectAccountLines(organization, code) {
  return collectPostedLines(organization).filter((line) => line.account === code);
}
