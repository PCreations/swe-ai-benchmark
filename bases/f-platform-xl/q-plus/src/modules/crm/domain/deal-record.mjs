/**
 * Deal records (doc §3.3).
 */
import { weightedCents } from './money.mjs';
import { LOST_STAGE, isOpenStage, stageProbability } from './stages.mjs';

/**
 * @typedef {{ stage: string, at: string, amount_cents: number }} HistoryEntry
 *
 * @typedef {object} DealRecord
 * @property {string} deal_id
 * @property {string} contact_id
 * @property {string | null} company_id copied from the contact at creation, never recomputed
 * @property {string} title
 * @property {number} amount_cents
 * @property {string} stage
 * @property {string | null} expected_close
 * @property {string | null} lost_reason
 * @property {string} created_at
 * @property {string} updated_at
 * @property {string | null} closed_at
 * @property {HistoryEntry[]} history
 */

/** Builds a history entry. */
export function historyEntry(stage, at, amountCents) {
  return { stage, at, amount_cents: amountCents };
}

/**
 * Creates an open deal.
 * @param {{ dealId: string, contactId: string, companyId: string | null, title: string,
 *   amountCents: number, stage: string, expectedClose: string | null }} fields
 * @param {string} at
 * @returns {DealRecord}
 */
export function newDealRecord(fields, at) {
  return {
    deal_id: fields.dealId,
    contact_id: fields.contactId,
    company_id: fields.companyId,
    title: fields.title,
    amount_cents: fields.amountCents,
    stage: fields.stage,
    expected_close: fields.expectedClose,
    lost_reason: null,
    created_at: at,
    updated_at: at,
    closed_at: null,
    history: [historyEntry(fields.stage, at, fields.amountCents)],
  };
}

/**
 * The `deal` view: the record plus the probability of its stage and its own weighted amount.
 * @param {DealRecord} deal
 * @returns {object}
 */
export function dealView(deal) {
  const probability = stageProbability(deal.stage);
  return {
    ...deal,
    probability_pct: probability,
    weighted_cents: weightedCents(deal.amount_cents, probability),
    history: deal.history.map((entry) => ({ ...entry })),
  };
}

/**
 * Applies an accepted `crm.move_deal` (doc §5.12, effects).
 * @param {DealRecord} deal mutated in place
 * @param {{ stage: string, amountCents: number, reason: string | null, at: string }} move
 */
export function applyDealMove(deal, { stage, amountCents, reason, at }) {
  deal.amount_cents = amountCents;
  deal.stage = stage;
  deal.lost_reason = stage === LOST_STAGE ? reason : null;
  deal.closed_at = isOpenStage(stage) ? null : at;
  deal.updated_at = at;
  deal.history.push(historyEntry(stage, at, amountCents));
}
