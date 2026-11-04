/**
 * Vocabulary of the history (§6): entry kinds and actions.
 */

/** Kind of an entry. */
export const HISTORY_KINDS = Object.freeze({
  SETTING: 'setting',
  FLAG: 'flag',
});

/** Action of an entry. */
export const HISTORY_ACTIONS = Object.freeze({
  DEFINE: 'define',
  REDEFINE: 'redefine',
  SET: 'set',
  UNSET: 'unset',
  LOCK: 'lock',
  UNLOCK: 'unlock',
  FLAG_DEFINE: 'flag_define',
  FLAG_UPDATE: 'flag_update',
});

/**
 * Action recorded by `set_lock` for a new lock state.
 * @param {boolean} locked
 * @returns {string}
 */
export function lockActionFor(locked) {
  return locked ? HISTORY_ACTIONS.LOCK : HISTORY_ACTIONS.UNLOCK;
}
