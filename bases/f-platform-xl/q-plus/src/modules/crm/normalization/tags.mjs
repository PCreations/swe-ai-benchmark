/**
 * Contact tags (doc §4.4).
 */
import { sortedUniqueStrings } from '../shared/ordering.mjs';
import { lowerAscii, trimFormatSpaces } from '../shared/whitespace.mjs';

/** A normalised tag: 1 to 32 characters in `[a-z0-9-]`. */
const TAG_SHAPE = /^[a-z0-9-]{1,32}$/;

/**
 * Normalises one tag: edge spaces trimmed, ASCII lowercased, then matched against the format.
 * @param {unknown} raw
 * @returns {string | null} the tag, or `null` when it is not a valid tag
 */
export function normalizeTag(raw) {
  if (typeof raw !== 'string') {
    return null;
  }
  const tag = lowerAscii(trimFormatSpaces(raw));
  return TAG_SHAPE.test(tag) ? tag : null;
}

/**
 * Normalises a list of tags: every tag normalised, duplicates removed, sorted by code points.
 * One invalid tag invalidates the whole list.
 * @param {unknown[]} rawTags
 * @returns {string[] | null}
 */
export function normalizeTagList(rawTags) {
  const tags = rawTags.map(normalizeTag);
  return tags.includes(null) ? null : sortedUniqueStrings(tags);
}

/** Union of two normalised tag lists, without duplicates and sorted (used by the merge). */
export function unionTagLists(left, right) {
  return sortedUniqueStrings([...left, ...right]);
}
