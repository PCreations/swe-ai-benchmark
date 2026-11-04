/**
 * Business checks about entries and periods, each throwing the documented error.
 */
import { alreadyExists, failedPrecondition, notFound, outOfRange } from '../errors/ledger-error.mjs';
import { isDateInClosedPeriod } from '../domain/periods.mjs';

/**
 * Returns the entry or throws `NOT_FOUND`.
 * @param {OrganizationState} organization
 * @param {string} entryId
 * @returns {EntryRecord}
 */
export function requireEntry(organization, entryId) {
  const entry = organization.entries.get(entryId);
  if (entry === undefined) {
    throw notFound(`entry ${entryId}`);
  }
  return entry;
}

/**
 * Throws `ALREADY_EXISTS` when an entry (draft or posted) has the identifier.
 * @param {OrganizationState} organization
 * @param {string} entryId
 */
export function ensureEntryIdFree(organization, entryId) {
  if (organization.entries.has(entryId)) {
    throw alreadyExists(`entry ${entryId}`);
  }
}

/**
 * Throws `FAILED_PRECONDITION` when the period of the date is closed.
 * @param {OrganizationState} organization
 * @param {string} date
 */
export function ensureDateOpen(organization, date) {
  if (isDateInClosedPeriod(organization.closedThrough, date)) {
    throw failedPrecondition(`period of ${date} is closed`);
  }
}

/**
 * Throws `OUT_OF_RANGE` when `from > to` (fixed-format strings).
 * @param {string} from
 * @param {string} to
 */
export function ensureOrderedBounds(from, to) {
  if (from > to) {
    throw outOfRange('from is after to');
  }
}
