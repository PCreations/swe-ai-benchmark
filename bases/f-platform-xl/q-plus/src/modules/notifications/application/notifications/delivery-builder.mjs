import { categoryPreference } from '../../domain/preferences/default-preferences.mjs';
import { planDelivery } from '../../domain/sending/delivery-planner.mjs';
import { createDelivery } from '../../domain/sending/delivery.mjs';
import { adaptToChannel } from '../../rendering/channel-adapter.mjs';

/**
 * Builds the deliveries of a `send` (§6.2): one per enabled channel of the
 * template category, in canonical channel order (preferences store the
 * channels already in that order), with content adapted to the channel
 * and the initial state given by the planner.
 *
 * @param {{ category: string, preferences: Preferences,
 *   message: { subject: string, body: string }, at: string }} input
 * @returns {Delivery[]}
 */
export function buildDeliveries(input) {
  const entry = categoryPreference(input.preferences, input.category);
  return entry.channels.map((channel) => createDelivery(
    channel,
    adaptToChannel(channel, input.message),
    planDelivery({
      channel,
      category: input.category,
      digest: entry.digest,
      preferences: input.preferences,
      at: input.at,
    }),
  ));
}
