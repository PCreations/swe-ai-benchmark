/**
 * Caller-supplied identifiers (doc §2.3): 1 to 64 characters in `[A-Za-z0-9_-]`.
 *
 * Identifiers are only ever used as `Map` keys, so words such as `__proto__` or `constructor`
 * behave like any other key (doc §7).
 */

/** The identifier format. */
const IDENTIFIER_SHAPE = /^[A-Za-z0-9_-]{1,64}$/;

/** Tells whether a value is a well-formed identifier. */
export function isIdentifier(value) {
  return typeof value === 'string' && IDENTIFIER_SHAPE.test(value);
}
