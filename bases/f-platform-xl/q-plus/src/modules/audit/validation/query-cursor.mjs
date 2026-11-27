/**
 * Cursor of `audit.query` (§6.4): `<order>:<seq>`, order `asc` or `desc`, seq decimal of 1 to 10
 * digits without leading zero. The order must equal the order of the request.
 */
import { invalidAuditArgument } from '../errors/audit-error.mjs';
import { QUERY_CURSOR_PATTERN } from './patterns.mjs';

/** @typedef {{ order: 'asc'|'desc', seq: number }} QueryCursor */

/** Separator between order and seq. */
export const QUERY_CURSOR_SEPARATOR = ':';

/**
 * Parses a cursor string.
 * @param {unknown} value
 * @returns {QueryCursor}
 */
export function queryCursorRule(value) {
  const match = typeof value === 'string' ? QUERY_CURSOR_PATTERN.exec(value) : null;
  if (match === null) {
    throw invalidAuditArgument('cursor is malformed');
  }
  return { order: match[1], seq: Number(match[2]) };
}

/**
 * Shape refinement: the cursor order must match the request order.
 * @param {{order: string, cursor?: QueryCursor}} parsed
 */
export function ensureCursorOrder(parsed) {
  if (parsed.cursor !== undefined && parsed.cursor.order !== parsed.order) {
    throw invalidAuditArgument('cursor order differs from the request order');
  }
}

/**
 * Renders a cursor.
 * @param {string} order
 * @param {number} seq
 * @returns {string}
 */
export function formatQueryCursor(order, seq) {
  return `${order}${QUERY_CURSOR_SEPARATOR}${seq}`;
}
