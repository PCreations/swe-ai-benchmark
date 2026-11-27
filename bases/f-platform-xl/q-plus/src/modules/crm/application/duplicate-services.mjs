/**
 * Duplicate detection use cases: `crm.find_duplicates` (doc §5.8) and `crm.scan_duplicates`
 * (doc §5.9).
 */
import { CRM_ERROR_CODES, ensureCrm, ensureValidArgument } from '../shared/errors.mjs';
import { compareCodePoints, comparingBy, compareNumbers, descending, thenComparing } from '../shared/ordering.mjs';
import { successResponse } from '../shared/responses.mjs';
import { isActiveContact, isMergedContact } from '../domain/contact-record.mjs';
import { assessDuplicate } from '../domain/duplicate-scoring.mjs';
import { collectDuplicatePairs, compareDuplicatePairs, duplicatePairView, pairCursorOf, parsePairCursor, scorePair } from '../domain/duplicate-pairs.mjs';
import { paginateSorted } from '../pagination/paginate.mjs';
import { parseArgs } from '../validation/arg-schema.mjs';
import { FIND_DUPLICATES_SCHEMA, SCAN_DUPLICATES_SCHEMA } from '../validation/discovery-schemas.mjs';
import { requireContact } from './contact-queries.mjs';

/** Candidate order: score descending, then contact id ascending. */
const compareCandidates = thenComparing(
  descending(comparingBy((candidate) => candidate.score, compareNumbers)),
  comparingBy((candidate) => candidate.contact_id, compareCodePoints),
);

/**
 * Scores every other active contact against `contact` and keeps those reaching `minScore`.
 * @param {OrgState} org
 * @param {ContactRecord} contact
 * @param {number} minScore
 * @returns {{ contact_id: string, score: number, level: string, reasons: string[] }[]}
 */
export function duplicateCandidates(org, contact, minScore) {
  return org.listContacts()
    .filter((other) => other.contact_id !== contact.contact_id && isActiveContact(other))
    .map((other) => ({ contact_id: other.contact_id, ...assessDuplicate(contact, other) }))
    .filter((candidate) => candidate.score >= minScore)
    .sort(compareCandidates);
}

/**
 * `crm.find_duplicates`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @returns {object}
 */
export function executeFindDuplicates(store, rawArgs) {
  const args = parseArgs(rawArgs, FIND_DUPLICATES_SCHEMA);
  const org = store.readOrg(args.org);
  const contact = requireContact(org, args.contact_id);
  ensureCrm(!isMergedContact(contact), CRM_ERROR_CODES.FAILED_PRECONDITION);
  const candidates = duplicateCandidates(org, contact, args.min_score).slice(0, args.limit);
  return successResponse({ contact_id: contact.contact_id, candidates });
}

/**
 * Resolves a scan cursor into the pair it designates, scored with current values; throws
 * INVALID_ARGUMENT when the cursor is malformed or names an unknown contact.
 * @param {OrgState} org
 * @param {string | undefined} cursor
 * @returns {DuplicatePair | undefined}
 */
export function resolvePairCursor(org, cursor) {
  if (cursor === undefined) {
    return undefined;
  }
  const ids = parsePairCursor(cursor);
  ensureValidArgument(ids !== null);
  const first = org.findContact(ids.a);
  const second = org.findContact(ids.b);
  ensureValidArgument(first !== undefined && second !== undefined);
  return scorePair(first, second);
}

/**
 * `crm.scan_duplicates`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @returns {object}
 */
export function executeScanDuplicates(store, rawArgs) {
  const args = parseArgs(rawArgs, SCAN_DUPLICATES_SCHEMA);
  const org = store.readOrg(args.org);
  const cursorItem = resolvePairCursor(org, args.cursor);
  const pairs = collectDuplicatePairs(org.listContacts().filter(isActiveContact), args.min_score);
  const { page, nextCursor, total } = paginateSorted({
    items: pairs,
    compare: compareDuplicatePairs,
    cursorItem,
    limit: args.limit,
    cursorOf: pairCursorOf,
  });
  return successResponse({ pairs: page.map(duplicatePairView), next_cursor: nextCursor, total });
}
