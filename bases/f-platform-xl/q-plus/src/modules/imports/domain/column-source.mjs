import { headerKeyOf } from '../support/cell-trimming.mjs';

/**
 * Column sources of a mapping (doc §6.1): `#n` designates the n-th column
 * (1..999, no leading zero); anything else is a column name matched by
 * header key.
 */

const POSITIONAL_SOURCE_PATTERN = /^#[1-9][0-9]{0,2}$/;

/**
 * @typedef {{ kind: 'position', position: number } | { kind: 'name', key: string }} ParsedSource
 */

/**
 * True for a source that starts with `#` without being a valid `#n`.
 * @param {string} source normalised source
 * @returns {boolean}
 */
export function isMalformedPositionalSource(source) {
  return source.startsWith('#') && !POSITIONAL_SOURCE_PATTERN.test(source);
}

/**
 * Parses a normalised source.
 * @param {string} source
 * @returns {ParsedSource}
 */
export function parseColumnSource(source) {
  if (POSITIONAL_SOURCE_PATTERN.test(source)) {
    return { kind: 'position', position: Number(source.slice(1)) };
  }
  return { kind: 'name', key: headerKeyOf(source) };
}

/**
 * Zero-based column index designated by a source in a file, or -1 when the
 * source does not resolve (position beyond the width, unknown name, or a
 * name without header).
 * @param {string} source normalised source
 * @param {{ columns: string[] | null, column_count: number }} upload
 * @returns {number}
 */
export function resolveColumnIndex(source, upload) {
  const parsed = parseColumnSource(source);
  if (parsed.kind === 'position') {
    return parsed.position <= upload.column_count ? parsed.position - 1 : -1;
  }
  if (upload.columns === null) {
    return -1;
  }
  return upload.columns.findIndex((name) => headerKeyOf(name) === parsed.key);
}
