/**
 * Stock movement entity (doc §3.3). Movements are append-only.
 */

const MOVEMENT_PREFIX = 'MV-';
const MOVEMENT_NUMBER_WIDTH = 6;

/**
 * @typedef {object} Movement
 * @property {string} movement_id
 * @property {string} item_id
 * @property {string} kind
 * @property {string} location
 * @property {string | null} to_location
 * @property {number} quantity
 * @property {number} delta
 * @property {string} at
 * @property {string | null} note
 */

/**
 * `MV-` followed by the number on at least six digits.
 * @param {number} sequence 1-based
 * @returns {string}
 */
export function formatMovementId(sequence) {
  return MOVEMENT_PREFIX + String(sequence).padStart(MOVEMENT_NUMBER_WIDTH, '0');
}

/**
 * Digits of a movement identifier or cursor without leading zeros
 * (`"0"` for an all-zero number).
 * @param {string} movementId `MV-` + digits
 * @returns {string}
 */
export function movementDigits(movementId) {
  const stripped = movementId.slice(MOVEMENT_PREFIX.length).replace(/^0+/, '');
  return stripped === '' ? '0' : stripped;
}

/**
 * Numeric comparison of two movement identifiers, exact for any number of
 * digits (no float conversion).
 * @param {string} left
 * @param {string} right
 * @returns {number}
 */
export function compareMovementNumbers(left, right) {
  const a = movementDigits(left);
  const b = movementDigits(right);
  if (a.length !== b.length) {
    return a.length - b.length;
  }
  if (a === b) {
    return 0;
  }
  return a < b ? -1 : 1;
}

/**
 * Builds a movement record.
 * @param {object} spec
 * @param {number} spec.sequence organisation sequence number
 * @param {string} spec.itemId
 * @param {string} spec.kind
 * @param {string} spec.location
 * @param {string | null} [spec.toLocation]
 * @param {number} spec.quantity
 * @param {number} spec.delta
 * @param {string} spec.at
 * @param {string | null} [spec.note]
 * @returns {Movement}
 */
export function newMovement(spec) {
  return {
    movement_id: formatMovementId(spec.sequence),
    item_id: spec.itemId,
    kind: spec.kind,
    location: spec.location,
    to_location: spec.toLocation ?? null,
    quantity: spec.quantity,
    delta: spec.delta,
    at: spec.at,
    note: spec.note ?? null,
  };
}

/**
 * The nine-key movement view (a copy, so callers cannot alter history).
 * @param {Movement} movement
 * @returns {Movement}
 */
export function movementView(movement) {
  return { ...movement };
}
