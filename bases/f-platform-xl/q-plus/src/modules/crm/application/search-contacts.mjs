/**
 * `crm.search_contacts` (doc §5.17): filtered, sorted and paginated contact search.
 */
import { ensureValidArgument } from '../shared/errors.mjs';
import { successResponse } from '../shared/responses.mjs';
import { contactView } from '../domain/contact-record.mjs';
import { compileContactFilter } from '../domain/contact-filters.mjs';
import { contactComparator } from '../domain/listing-orders.mjs';
import { paginateSorted } from '../pagination/paginate.mjs';
import { hasArg, parseArgs } from '../validation/arg-schema.mjs';
import { SEARCH_CONTACTS_SCHEMA } from '../validation/discovery-schemas.mjs';

/**
 * Resolves the cursor contact; a cursor that designates no contact of the organisation (whatever
 * its status) is an INVALID_ARGUMENT.
 * @param {OrgState} org
 * @param {Record<string, any>} args
 * @returns {ContactRecord | undefined}
 */
export function resolveContactCursor(org, args) {
  if (!hasArg(args, 'cursor')) {
    return undefined;
  }
  const contact = org.findContact(args.cursor);
  ensureValidArgument(contact !== undefined);
  return contact;
}

/**
 * `crm.search_contacts`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @returns {object}
 */
export function executeSearchContacts(store, rawArgs) {
  const args = parseArgs(rawArgs, SEARCH_CONTACTS_SCHEMA);
  const matches = compileContactFilter(args);
  const org = store.readOrg(args.org);
  const cursorItem = resolveContactCursor(org, args);
  const compare = contactComparator(args.sort);
  const { page, nextCursor, total } = paginateSorted({
    items: org.listContacts().filter(matches).sort(compare),
    compare,
    cursorItem,
    limit: args.limit,
    cursorOf: (contact) => contact.contact_id,
  });
  return successResponse({ items: page.map(contactView), next_cursor: nextCursor, total });
}
