import { headerKeyOf, normalizeColumnName } from '../support/cell-trimming.mjs';
import { ParseErrorReason } from './csv-characters.mjs';

/**
 * Header record analysis (doc §5.3): names are trimmed then NFC; an empty
 * name gives `empty_header`; two names with the same header key give
 * `duplicate_header`.
 */

/**
 * @typedef {{ ok: true, columns: string[] } | { ok: false, reason: string }} HeaderAnalysis
 */

/**
 * True when some normalised name is empty.
 * @param {string[]} names normalised names
 * @returns {boolean}
 */
function hasEmptyName(names) {
  return names.some((name) => name === '');
}

/**
 * True when two raw names share a header key.
 * @param {string[]} rawNames
 * @returns {boolean}
 */
function hasDuplicateKey(rawNames) {
  const seen = new Set();
  for (const name of rawNames) {
    const key = headerKeyOf(name);
    if (seen.has(key)) {
      return true;
    }
    seen.add(key);
  }
  return false;
}

/**
 * Analyses the raw fields of the header record. An empty name is reported
 * before a duplicate, whatever their positions.
 * @param {string[]} rawNames
 * @returns {HeaderAnalysis}
 */
export function analyzeHeader(rawNames) {
  const columns = rawNames.map(normalizeColumnName);
  if (hasEmptyName(columns)) {
    return { ok: false, reason: ParseErrorReason.EMPTY_HEADER };
  }
  if (hasDuplicateKey(rawNames)) {
    return { ok: false, reason: ParseErrorReason.DUPLICATE_HEADER };
  }
  return { ok: true, columns };
}
