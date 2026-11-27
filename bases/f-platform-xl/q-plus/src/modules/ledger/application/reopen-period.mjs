/**
 * `ledger.reopen_period` (§4.12).
 */
import { failedPrecondition } from '../errors/ledger-error.mjs';
import { previousPeriod } from '../domain/periods.mjs';
import { parseArguments } from '../validation/arg-parser.mjs';
import { PERIOD_SCHEMA } from '../validation/schemas/period-schemas.mjs';

/**
 * Reopens the last closed period; earlier periods stay closed.
 * @param {LedgerStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function reopenPeriodService(store, args) {
  const input = parseArguments(args, PERIOD_SCHEMA);
  const organization = store.read(input.org);
  if (organization.closedThrough !== input.period) {
    throw failedPrecondition('only the last closed period can be reopened');
  }
  organization.closedThrough = previousPeriod(input.period);
  return { ok: true, reopened: input.period, closed_through: organization.closedThrough };
}
