import { requireShape } from '../../validation/argument-shape.mjs';
import { FLUSH_SHAPE } from '../../validation/schemas/delivery-schemas.mjs';
import { planFlush } from '../../scheduler/flush-planner.mjs';
import { releaseDelivery, digestDelivery } from '../../domain/sending/delivery.mjs';
import { composeDigest, formatDigestId } from '../../domain/digests/digest.mjs';
import { success } from '../../format/envelopes.mjs';
import { toFlushedDigest, toReleasedEntry } from '../../format/digest-views.mjs';
import { persistOrg } from '../service-context.mjs';

/**
 * `notifications.flush` (§6.3, §6.4, §7.9): releases the due deferred
 * deliveries, then forms the due digests, each receiving the next `DG-`
 * identifier of the organisation.
 *
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function flushDeliveries(context, rawArgs, request) {
  const args = requireShape(rawArgs, FLUSH_SHAPE);
  const state = context.repository.load(args.org);
  const plan = planFlush(state.notifications.values(), request.at);
  for (const due of plan.released) releaseDelivery(due.delivery);
  const digests = plan.groups.map((group) => formDigest(state, group, request.at));
  if (plan.released.length > 0 || digests.length > 0) persistOrg(context, args.org, state);
  return success({ released: plan.released.map(toReleasedEntry), digests: digests.map(toFlushedDigest) });
}

/**
 * @param {OrgNotifications} state
 * @param {DigestGroup} group
 * @param {string} at
 * @returns {Digest}
 */
function formDigest(state, group, at) {
  const digest = composeDigest({
    digestId: formatDigestId(state.nextDigestNumber()),
    recipient: group.recipient,
    category: group.category,
    releaseAt: group.releaseAt,
    at,
    notifications: group.members.map((member) => member.notification),
  });
  for (const member of group.members) digestDelivery(member.delivery, digest.digest_id);
  state.digests.set(digest.digest_id, digest);
  return digest;
}
