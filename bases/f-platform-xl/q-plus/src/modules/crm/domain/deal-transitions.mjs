/**
 * Pipeline transitions of `crm.move_deal` (doc §5.12): which moves are refused, and how an
 * accepted move is named.
 */
import { CRM_ERROR_CODES } from '../shared/errors.mjs';
import { LOST_STAGE, WON_STAGE, isOpenStage, stageRank } from './stages.mjs';

/** Names of the transitions. */
export const TRANSITIONS = Object.freeze({
  WON: 'won',
  LOST: 'lost',
  REOPENED: 'reopened',
  FORWARD: 'forward',
  BACKWARD: 'backward',
});

/**
 * Tells whether an open-to-open move goes back more than one stage.
 * @param {string} current
 * @param {string} target
 * @returns {boolean}
 */
export function isBackwardJump(current, target) {
  const bothOpen = isOpenStage(current) && isOpenStage(target);
  return bothOpen && stageRank(target) < stageRank(current) - 1;
}

/**
 * Applies the business checks 3 to 7 of `crm.move_deal`, in the documented order.
 * @param {string} current the deal's stage
 * @param {string} target the requested stage
 * @param {number} effectiveAmount the amount the deal would have after the move
 * @returns {string | null} the error code of the first failing check, or `null`
 */
export function moveRejection(current, target, effectiveAmount) {
  if (current === WON_STAGE) {
    return CRM_ERROR_CODES.FAILED_PRECONDITION;
  }
  if (target === current) {
    return CRM_ERROR_CODES.CONFLICT;
  }
  if (current === LOST_STAGE && target === WON_STAGE) {
    return CRM_ERROR_CODES.FAILED_PRECONDITION;
  }
  if (isBackwardJump(current, target)) {
    return CRM_ERROR_CODES.FAILED_PRECONDITION;
  }
  const winsNothing = target === WON_STAGE && effectiveAmount === 0;
  return winsNothing ? CRM_ERROR_CODES.FAILED_PRECONDITION : null;
}

/**
 * Names an accepted transition: the first applicable of won, lost, reopened, forward, backward.
 * @param {string} current
 * @param {string} target
 * @returns {string}
 */
export function classifyTransition(current, target) {
  if (target === WON_STAGE) {
    return TRANSITIONS.WON;
  }
  if (target === LOST_STAGE) {
    return TRANSITIONS.LOST;
  }
  if (current === LOST_STAGE) {
    return TRANSITIONS.REOPENED;
  }
  return stageRank(target) > stageRank(current) ? TRANSITIONS.FORWARD : TRANSITIONS.BACKWARD;
}
