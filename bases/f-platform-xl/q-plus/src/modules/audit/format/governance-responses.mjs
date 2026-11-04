/**
 * Success responses of retention, purge, holds and stats, fields in documented order.
 */
import { toHoldView } from '../domain/legal-hold.mjs';
import { firstRetainedSeq, retainedCount } from '../domain/log-metrics.mjs';

/**
 * `set_retention` (§6.9).
 * @param {number|null} days
 * @param {number|null} previous
 * @returns {object}
 */
export function retentionResponse(days, previous) {
  return { ok: true, retention_days: days, previous };
}

/**
 * `purge` (§6.10).
 * @param {PurgePlan} plan
 * @param {OrganizationLog} log after the purge
 * @returns {object}
 */
export function purgeResponse(plan, log) {
  return {
    ok: true,
    cutoff: plan.cutoff,
    purged: plan.count,
    purged_through: log.purgedThrough,
    anchor_hash: log.anchorHash,
    stopped_by_hold: plan.stoppedByHold,
    remaining: retainedCount(log),
  };
}

/**
 * `place_hold` (§6.11).
 * @param {LegalHold} hold
 * @param {number} matching
 * @returns {object}
 */
export function placeHoldResponse(hold, matching) {
  return { ok: true, hold: toHoldView(hold), matching };
}

/**
 * `release_hold` (§6.12).
 * @param {string} holdId
 * @param {number} remainingHolds
 * @returns {object}
 */
export function releaseHoldResponse(holdId, remainingHolds) {
  return { ok: true, hold_id: holdId, released: true, remaining_holds: remainingHolds };
}

/**
 * `stats` (§6.13).
 * @param {string} org
 * @param {OrganizationLog} log
 * @param {object[]} holds sorted hold views
 * @returns {object}
 */
export function statsResponse(org, log, holds) {
  return {
    ok: true,
    org,
    count: retainedCount(log),
    first_seq: firstRetainedSeq(log),
    last_seq: log.lastSeq,
    head_hash: log.headHash,
    purged_through: log.purgedThrough,
    anchor_hash: log.anchorHash,
    retention_days: log.retentionDays,
    last_at: log.lastAt,
    holds,
  };
}
