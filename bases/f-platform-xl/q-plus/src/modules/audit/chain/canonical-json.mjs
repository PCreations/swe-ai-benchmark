/**
 * Canonical serialisation `C(v)` (§4.1): no whitespace, integers in minimal decimal form, strings
 * escaped with the short escapes and lowercase `\u00xx` for other control characters, every other
 * code point written as is, object keys sorted by code points.
 */
import { compareByCodePoints } from '../domain/compare.mjs';

/** Short escapes of §4.1. */
const SHORT_ESCAPES = Object.freeze({
  '"': '\\"',
  '\\': '\\\\',
  '\b': '\\b',
  '\t': '\\t',
  '\n': '\\n',
  '\f': '\\f',
  '\r': '\\r',
});

/**
 * Escaped form of one character.
 * @param {string} character one code point
 * @returns {string}
 */
export function escapeCanonicalCharacter(character) {
  const short = SHORT_ESCAPES[character];
  if (short !== undefined) {
    return short;
  }
  const point = character.codePointAt(0);
  return point < 0x20 ? `\\u${point.toString(16).padStart(4, '0')}` : character;
}

/**
 * Canonical string literal.
 * @param {string} text
 * @returns {string}
 */
export function canonicalString(text) {
  let body = '';
  for (const character of text) {
    body += escapeCanonicalCharacter(character);
  }
  return `"${body}"`;
}

/**
 * Canonical integer: minimal decimal digits, `-` when negative, `-0` written `0`.
 * @param {number} value safe integer
 * @returns {string}
 */
export function canonicalInteger(value) {
  if (!Number.isSafeInteger(value)) {
    throw new TypeError('canonical form only covers safe integers');
  }
  return value === 0 ? '0' : String(value);
}

/**
 * Canonical object: pairs sorted by key code points.
 * @param {Record<string, unknown>} value
 * @returns {string}
 */
export function canonicalObject(value) {
  const keys = Object.keys(value).sort(compareByCodePoints);
  return `{${keys.map((key) => `${canonicalString(key)}:${canonicalize(value[key])}`).join(',')}}`;
}

/**
 * `C(v)` of any JSON value (null, boolean, safe integer, string, list, object).
 * @param {unknown} value
 * @returns {string}
 */
export function canonicalize(value) {
  if (value === null || typeof value === 'boolean') {
    return String(value);
  }
  if (typeof value === 'number') {
    return canonicalInteger(value);
  }
  if (typeof value === 'string') {
    return canonicalString(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalize(item)).join(',')}]`;
  }
  return canonicalObject(value);
}
