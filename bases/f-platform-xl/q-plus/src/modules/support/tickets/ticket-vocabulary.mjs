/**
 * Closed vocabularies of the ticket domain.
 */

/** Priorities, in increasing order of urgency. */
export const PRIORITIES = Object.freeze(['low', 'normal', 'high', 'urgent']);

/** Every ticket status, in documentation order. */
export const STATUSES = Object.freeze(['new', 'open', 'pending', 'resolved', 'closed', 'cancelled']);

/** Statuses in which a ticket is still being worked on. */
export const ACTIVE_STATUSES = Object.freeze(['new', 'open', 'pending']);

/** Statuses after which nothing can happen to a ticket. */
export const TERMINAL_STATUSES = Object.freeze(['closed', 'cancelled']);

/** Statuses during which the resolution clock is paused. */
export const PAUSING_STATUSES = Object.freeze(['pending', 'resolved']);

/** Kinds of comment authors. */
export const AUTHOR_KINDS = Object.freeze(['agent', 'requester']);

/** Visibilities of a comment. */
export const VISIBILITIES = Object.freeze(['public', 'internal']);

/** Default priority of a new ticket. */
export const DEFAULT_PRIORITY = 'normal';

/**
 * @param {string} status
 * @returns {boolean}
 */
export function isActiveStatus(status) {
  return ACTIVE_STATUSES.includes(status);
}

/**
 * @param {string} status
 * @returns {boolean}
 */
export function isTerminalStatus(status) {
  return TERMINAL_STATUSES.includes(status);
}

/**
 * @param {string} status
 * @returns {boolean}
 */
export function isPausingStatus(status) {
  return PAUSING_STATUSES.includes(status);
}

/**
 * The priority one notch above (`urgent` stays `urgent`).
 * @param {string} priority
 * @returns {string}
 */
export function raisedPriority(priority) {
  const index = PRIORITIES.indexOf(priority);
  return PRIORITIES[Math.min(index + 1, PRIORITIES.length - 1)];
}
