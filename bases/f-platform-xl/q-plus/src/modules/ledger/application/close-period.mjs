/**
 * `ledger.close_period` (§4.11).
 */
import { conflict, failedPrecondition } from '../errors/ledger-error.mjs';
import { draftEntriesOf, postedEntriesOf } from '../domain/organization.mjs';
import { isPeriodClosed, periodOfDate, periodOfInstant } from '../domain/periods.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { PERIOD_SCHEMA } from '../validation/schemas/period-schemas.mjs';

/**
 * Checks 2 to 4 in order.
 * @param {OrganizationState} organization
 * @param {string} period
 * @param {string} at
 */
export function checkClosablePeriod(organization, period, at) {
  if (isPeriodClosed(organization.closedThrough, period)) {
    throw conflict(`period ${period} is already closed`);
  }
  if (period >= periodOfInstant(at)) {
    throw failedPrecondition('only past periods can be closed');
  }
  const blocking = draftEntriesOf(organization).some((entry) => periodOfDate(entry.date) <= period);
  if (blocking) {
    throw failedPrecondition('a draft is dated in the closed range');
  }
}

/**
 * Number of posted entries whose period lies in `(previous, period]`.
 * @param {OrganizationState} organization
 * @param {string|null} previous
 * @param {string} period
 * @returns {number}
 */
export function countNewlyClosedEntries(organization, previous, period) {
  return postedEntriesOf(organization).filter((entry) => {
    const entryPeriod = periodOfDate(entry.date);
    return (previous === null || entryPeriod > previous) && entryPeriod <= period;
  }).length;
}

/**
 * Closes every period up to `period` included.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @param {{at: string}} request
 * @returns {object}
 */
export function closePeriodService(store, args, request) {
  const input = parseArguments(args, PERIOD_SCHEMA);
  checkClosablePeriod(store.read(input.org), input.period, request.at);
  const organization = store.write(input.org);
  const previous = organization.closedThrough;
  const postedCount = countNewlyClosedEntries(organization, previous, input.period);
  organization.closedThrough = input.period;
  return {
    ok: true,
    closed_through: input.period,
    previously_closed_through: previous,
    posted_entries: postedCount,
  };
}
