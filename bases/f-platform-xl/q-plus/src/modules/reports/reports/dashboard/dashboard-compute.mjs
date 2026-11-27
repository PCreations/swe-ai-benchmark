import { sumCounters } from '../../shared/collections.mjs';
import { basisPointsOrNull } from '../../shared/rounding.mjs';
import { enumerateMonths } from '../../time/month-arithmetic.mjs';
import { monthlyAssets, monthlyHours, monthlyIncome, monthlyMovementCounts, monthlyTickets } from './dashboard-sources.mjs';

/** Rows and totals of `reports.dashboard` (doc §5.8). */

/** Fields summed over the rows in the totals. */
export const DASHBOARD_SUM_FIELDS = Object.freeze([
  'stock_movements', 'tickets_created', 'tickets_sla_met', 'worked_minutes', 'overtime_minutes',
  'revenue_cents', 'expense_cents', 'net_income_cents',
]);

/**
 * Reads every monthly measure of the interval.
 * @param {{ org: string, at: string }} context
 */
export function readDashboardMeasures(sources, context, months) {
  return {
    assets: monthlyAssets(sources.inventory, context.org, months),
    movements: monthlyMovementCounts(sources.inventory, context.org, months),
    tickets: monthlyTickets(sources.support.tickets(context.org, context.at)),
    hours: monthlyHours(sources.staff.weeklyHours(context.org)),
    income: monthlyIncome(sources.ledger, context.org, months),
  };
}

/** The row of one month, even empty. */
export function dashboardRow(month, measures) {
  const tickets = measures.tickets.get(month) ?? { created: 0, met: 0 };
  const hours = measures.hours.get(month) ?? { worked: 0, overtime: 0 };
  const income = measures.income.get(month) ?? { revenue: 0, expense: 0 };
  return {
    month,
    ...measures.assets.get(month),
    stock_movements: measures.movements.get(month),
    tickets_created: tickets.created,
    tickets_sla_met: tickets.met,
    sla_compliance_bp: basisPointsOrNull(tickets.met, tickets.created),
    worked_minutes: hours.worked,
    overtime_minutes: hours.overtime,
    revenue_cents: income.revenue,
    expense_cents: income.expense,
    net_income_cents: income.revenue - income.expense,
  };
}

/**
 * Totals: assets of the last month, sums of the other measures, compliance
 * recomputed on the sums.
 * @param {object[]} rows at least one row
 */
export function dashboardTotals(rows) {
  const last = rows[rows.length - 1];
  const sums = sumCounters(rows, DASHBOARD_SUM_FIELDS);
  return {
    assets_count: last.assets_count,
    assets_book_value_cents: last.assets_book_value_cents,
    ...sums,
    sla_compliance_bp: basisPointsOrNull(sums.tickets_sla_met, sums.tickets_created),
  };
}

/** @param {{ org: string, at: string }} context */
export function computeDashboard(params, sources, context) {
  const months = enumerateMonths(params.from_month, params.to_month);
  const measures = readDashboardMeasures(sources, context, months);
  const rows = months.map((month) => dashboardRow(month, measures));
  return { rows, sections: {}, totals: dashboardTotals(rows) };
}
