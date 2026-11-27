/**
 * Pipeline summary (doc §5.14): per-stage totals, forecast, win rate, stale and overdue counts.
 */
import { compareCodePoints } from '../shared/ordering.mjs';
import { dateOfInstant, secondsBetween } from '../shared/calendar.mjs';
import { sumCents, weightedCents } from './money.mjs';
import { LOST_STAGE, PIPELINE_STAGES, WON_STAGE, isOpenStage } from './stages.mjs';

/** A deal is stale when untouched for at least 30 days. */
export const STALE_AFTER_SECONDS = 30 * 86400;

/** Basis points in 100 %. */
const BASIS_POINTS = 10000;

/**
 * @typedef {{ stage: string, count: number, amount_cents: number, probability_pct: number,
 *   weighted_cents: number }} StageTotals
 */

/**
 * Totals of one stage; the weighted rounding applies to the stage total.
 * @param {StageDefinition} definition
 * @param {DealRecord[]} deals
 * @returns {StageTotals}
 */
export function stageTotals(definition, deals) {
  const inStage = deals.filter((deal) => deal.stage === definition.stage);
  const amount = sumCents(inStage.map((deal) => deal.amount_cents));
  return {
    stage: definition.stage,
    count: inStage.length,
    amount_cents: amount,
    probability_pct: definition.probabilityPct,
    weighted_cents: weightedCents(amount, definition.probabilityPct),
  };
}

/**
 * Win rate in basis points, or `null` when no deal is closed.
 * @param {number} wonCount
 * @param {number} lostCount
 * @returns {number | null}
 */
export function winRateBasisPoints(wonCount, lostCount) {
  const closed = wonCount + lostCount;
  return closed === 0 ? null : Math.floor((wonCount * BASIS_POINTS) / closed);
}

/** Open deals untouched for 30 days or more at `at`. */
export function countStaleDeals(openDeals, at) {
  return openDeals.filter((deal) => secondsBetween(at, deal.updated_at) >= STALE_AFTER_SECONDS).length;
}

/**
 * Open deals whose expected close date is strictly before the date of `at`.
 * @param {DealRecord[]} openDeals
 * @param {string} at
 * @returns {number}
 */
export function countOverdueDeals(openDeals, at) {
  const today = dateOfInstant(at);
  return openDeals.filter((deal) => deal.expected_close !== null && compareCodePoints(deal.expected_close, today) < 0).length;
}

/** Sums a numeric field over stage totals. */
function sumField(totals, field) {
  return sumCents(totals.map((entry) => entry[field]));
}

/**
 * Computes the summary of a set of deals.
 * @param {DealRecord[]} deals the deals in scope
 * @param {string} at
 * @returns {object} the documented response fields (without `ok`)
 */
export function summarizePipeline(deals, at) {
  const stages = PIPELINE_STAGES.map((definition) => stageTotals(definition, deals));
  const openTotals = stages.filter((entry) => isOpenStage(entry.stage));
  const won = stages.find((entry) => entry.stage === WON_STAGE);
  const lost = stages.find((entry) => entry.stage === LOST_STAGE);
  const openDeals = deals.filter((deal) => isOpenStage(deal.stage));
  return {
    stages,
    open_count: sumField(openTotals, 'count'),
    open_amount_cents: sumField(openTotals, 'amount_cents'),
    forecast_cents: sumField(openTotals, 'weighted_cents'),
    won_count: won.count,
    won_amount_cents: won.amount_cents,
    lost_count: lost.count,
    lost_amount_cents: lost.amount_cents,
    win_rate_bp: winRateBasisPoints(won.count, lost.count),
    stale_count: countStaleDeals(openDeals, at),
    overdue_count: countOverdueDeals(openDeals, at),
  };
}
