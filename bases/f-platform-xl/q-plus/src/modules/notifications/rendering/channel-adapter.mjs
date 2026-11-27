import { truncateText } from '../shared/text-units.mjs';

/**
 * Adaptation of a rendered message to a channel (§5.7):
 *
 * | channel | subject           | body              |
 * |---------|-------------------|-------------------|
 * | email   | S                 | B                 |
 * | inapp   | S                 | B                 |
 * | sms     | null              | tronquer(B, 160)  |
 * | push    | tronquer(S, 65)   | tronquer(B, 120)  |
 */

/** Length limits of the constrained channels. */
export const CHANNEL_LIMITS = Object.freeze({ smsBody: 160, pushSubject: 65, pushBody: 120 });

/** @type {Readonly<Record<string, (message: { subject: string, body: string }) => { subject: string|null, body: string }>>} */
const ADAPTERS = Object.freeze({
  email: (message) => ({ subject: message.subject, body: message.body }),
  inapp: (message) => ({ subject: message.subject, body: message.body }),
  sms: (message) => ({ subject: null, body: truncateText(message.body, CHANNEL_LIMITS.smsBody) }),
  push: (message) => ({
    subject: truncateText(message.subject, CHANNEL_LIMITS.pushSubject),
    body: truncateText(message.body, CHANNEL_LIMITS.pushBody),
  }),
});

/**
 * @param {string} channel
 * @param {{ subject: string, body: string }} message
 * @returns {{ subject: string|null, body: string }}
 */
export function adaptToChannel(channel, message) {
  return ADAPTERS[channel](message);
}
