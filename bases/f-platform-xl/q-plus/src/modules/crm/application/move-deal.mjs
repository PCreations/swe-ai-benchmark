/**
 * `crm.move_deal` (doc §5.12): moves a deal along the pipeline.
 */
import { ensureValidArgument, raiseCrmError } from '../shared/errors.mjs';
import { successResponse } from '../shared/responses.mjs';
import { applyDealMove, dealView } from '../domain/deal-record.mjs';
import { classifyTransition, moveRejection } from '../domain/deal-transitions.mjs';
import { LOST_STAGE } from '../domain/stages.mjs';
import { hasArg, parseArgs } from '../validation/arg-schema.mjs';
import { MOVE_DEAL_SCHEMA } from '../validation/deal-schemas.mjs';
import { requireDeal } from './deal-services.mjs';

/**
 * Step 1: shape, and `reason` given exactly when the target stage is `lost`.
 * @param {unknown} rawArgs
 * @returns {Record<string, any>}
 */
export function parseDealMove(rawArgs) {
  const args = parseArgs(rawArgs, MOVE_DEAL_SCHEMA);
  ensureValidArgument(hasArg(args, 'reason') === (args.stage === LOST_STAGE));
  return args;
}

/**
 * `crm.move_deal`.
 * @param {CrmStore} store
 * @param {unknown} rawArgs
 * @param {string} at
 * @returns {object}
 */
export function executeMoveDeal(store, rawArgs, at) {
  const args = parseDealMove(rawArgs);
  const deal = requireDeal(store.readOrg(args.org), args.deal_id);
  const amountCents = hasArg(args, 'amount_cents') ? args.amount_cents : deal.amount_cents;
  const previousStage = deal.stage;
  const rejection = moveRejection(previousStage, args.stage, amountCents);
  if (rejection !== null) {
    raiseCrmError(rejection);
  }
  applyDealMove(deal, { stage: args.stage, amountCents, reason: args.reason ?? null, at });
  return successResponse({ deal: dealView(deal), transition: classifyTransition(previousStage, args.stage) });
}
