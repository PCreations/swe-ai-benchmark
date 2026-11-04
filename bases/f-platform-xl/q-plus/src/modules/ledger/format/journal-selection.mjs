/**
 * Selection of the exported journal (§4.15): posted entries dated within `[from, to]`, sorted by
 * date then number, with the export totals.
 */
import { chainComparators, compareCodePoints, compareIntegers } from '../domain/compare.mjs';
import { totalsOfLines } from '../domain/entry-totals.mjs';
import { postedEntriesOf } from '../domain/organization.mjs';
import { isWithin } from '../domain/periods.mjs';

/**
 * @typedef {object} JournalSelection
 * @property {string} org
 * @property {string} from
 * @property {string} to
 * @property {EntryRecord[]} entries
 * @property {number} entryCount
 * @property {number} lineCount
 * @property {number} debitTotal
 * @property {number} creditTotal
 */

/** Export order: date, then number. */
const compareJournalEntries = chainComparators(
  (a, b) => compareCodePoints(a.date, b.date),
  (a, b) => compareIntegers(a.number, b.number),
);

/**
 * Selects and totals the exported entries.
 * @param {OrganizationState} organization
 * @param {{org: string, from: string, to: string}} range
 * @returns {JournalSelection}
 */
export function selectJournal(organization, range) {
  const entries = postedEntriesOf(organization)
    .filter((entry) => isWithin(entry.date, range.from, range.to))
    .sort(compareJournalEntries);
  const totals = totalsOfLines(entries.flatMap((entry) => entry.lines));
  return {
    org: range.org,
    from: range.from,
    to: range.to,
    entries,
    entryCount: entries.length,
    lineCount: entries.reduce((sum, entry) => sum + entry.lines.length, 0),
    debitTotal: totals.debit,
    creditTotal: totals.credit,
  };
}
