/**
 * Appends new events at the head of an organisation chain (§6.1 effect).
 */
import { headLinkOf, nextPositionAfter } from '../chain/chain-link.mjs';
import { buildChainedEvent } from '../domain/audit-event.mjs';
import { pushChainedEvent } from '../domain/organization-log.mjs';

/**
 * Chains one event after the current head.
 * @param {OrganizationLog} log mutated
 * @param {EventInput} input
 * @param {{org: string, at: string}} context
 * @returns {AuditEvent}
 */
export function appendToChain(log, input, context) {
  const position = nextPositionAfter(headLinkOf(log));
  const event = buildChainedEvent(input, { ...position, at: context.at, org: context.org });
  pushChainedEvent(log, event);
  return event;
}
