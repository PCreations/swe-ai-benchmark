import { groupFor } from '../../shared/collections.mjs';
import { monthOfIsoWeek } from '../../time/iso-week.mjs';
import { lastDayOfMonth, monthStartInstant, shiftMonth } from '../../time/month-arithmetic.mjs';

/**
 * Monthly measures read from each source module for the dashboard (doc §5.8).
 * Every function returns a Map month → measures for the months of the interval.
 */

/**
 * Assets counted at the last day of each month and their book value.
 * @param {object} inventory reader
 * @returns {Map<string, { assets_count: number, assets_book_value_cents: number }>}
 */
export function monthlyAssets(inventory, org, months) {
  const measures = new Map();
  for (const month of months) {
    const items = inventory.valuedItems(org, lastDayOfMonth(month), null);
    const bookValue = items.reduce((sum, item) => sum + item.book_value_cents, 0);
    measures.set(month, { assets_count: items.length, assets_book_value_cents: bookValue });
  }
  return measures;
}

/**
 * Number of inventory movements per month (a transfer counts once).
 * @param {object} inventory reader
 * @param {string[]} months ascending
 */
export function monthlyMovementCounts(inventory, org, months) {
  const window = { from: monthStartInstant(months[0]), to: monthStartInstant(shiftMonth(months[months.length - 1], 1)) };
  const counts = new Map(months.map((month) => [month, 0]));
  for (const movement of inventory.movementsBetween(org, window)) {
    const month = movement.at.slice(0, 7);
    counts.set(month, counts.get(month) + 1);
  }
  return counts;
}

/**
 * Tickets created per month and, among them, those meeting their SLA.
 * @param {object[]} tickets ticket facts at `at`
 * @returns {Map<string, { created: number, met: number }>}
 */
export function monthlyTickets(tickets) {
  const measures = new Map();
  for (const ticket of tickets) {
    const measure = groupFor(measures, ticket.created_month, () => ({ created: 0, met: 0 }));
    measure.created += 1;
    if (ticket.sla_met) measure.met += 1;
  }
  return measures;
}

/**
 * Worked and overtime minutes of the weeks whose month (month of the
 * Thursday) is each month, all employees.
 * @returns {Map<string, { worked: number, overtime: number }>}
 */
export function monthlyHours(weeklyHours) {
  const measures = new Map();
  for (const hours of weeklyHours) {
    const measure = groupFor(measures, monthOfIsoWeek(hours.week), () => ({ worked: 0, overtime: 0 }));
    measure.worked += hours.worked_minutes;
    measure.overtime += hours.overtime_minutes;
  }
  return measures;
}

/**
 * Revenue (credit − debit on revenue accounts) and expense (debit − credit on
 * expense accounts) of each period.
 * @param {object} ledger reader
 * @param {string[]} months ascending
 * @returns {Map<string, { revenue: number, expense: number }>}
 */
export function monthlyIncome(ledger, org, months) {
  const types = new Map(ledger.accounts(org).map((account) => [account.code, account.type]));
  const measures = new Map();
  for (const movement of ledger.periodMovements(org, months[0], months[months.length - 1])) {
    const measure = groupFor(measures, movement.period, () => ({ revenue: 0, expense: 0 }));
    const type = types.get(movement.account);
    if (type === 'revenue') measure.revenue += movement.credit - movement.debit;
    if (type === 'expense') measure.expense += movement.debit - movement.credit;
  }
  return measures;
}
