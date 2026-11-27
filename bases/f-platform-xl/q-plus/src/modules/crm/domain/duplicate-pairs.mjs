/**
 * Duplicate pairs of an organisation (doc §5.9): every pair `{a, b}` of distinct active
 * contacts with `a < b`, scored, filtered by a minimum score and totally ordered.
 */
import { compareCodePoints, compareNumbers, comparingBy, descending, thenComparing } from '../shared/ordering.mjs';
import { isIdentifier } from '../shared/identifiers.mjs';
import { assessDuplicate } from './duplicate-scoring.mjs';

/**
 * @typedef {{ a: string, b: string, score: number, level: string, reasons: string[] }} DuplicatePair
 */

/**
 * Order of pairs: score descending, then `a` ascending, then `b` ascending.
 * @type {(x: DuplicatePair, y: DuplicatePair) => number}
 */
export const compareDuplicatePairs = thenComparing(
  descending(comparingBy((pair) => pair.score, compareNumbers)),
  comparingBy((pair) => pair.a, compareCodePoints),
  comparingBy((pair) => pair.b, compareCodePoints),
);

/**
 * Scores a pair of contacts given in id order.
 * @param {ContactRecord} first contact with the smaller id
 * @param {ContactRecord} second contact with the greater id
 * @returns {DuplicatePair}
 */
export function scorePair(first, second) {
  return { a: first.contact_id, b: second.contact_id, ...assessDuplicate(first, second) };
}

/**
 * All scored pairs of a set of contacts reaching `minScore`, in the documented order.
 * @param {ContactRecord[]} activeContacts
 * @param {number} minScore
 * @returns {DuplicatePair[]}
 */
export function collectDuplicatePairs(activeContacts, minScore) {
  const ordered = [...activeContacts].sort(comparingBy((contact) => contact.contact_id, compareCodePoints));
  const pairs = [];
  for (let i = 0; i < ordered.length; i += 1) {
    for (let j = i + 1; j < ordered.length; j += 1) {
      const pair = scorePair(ordered[i], ordered[j]);
      if (pair.score >= minScore) {
        pairs.push(pair);
      }
    }
  }
  return pairs.sort(compareDuplicatePairs);
}

/**
 * Parses a pair cursor `"<a>:<b>"`: two identifiers around a single `:`, with `a < b`.
 * @param {string} cursor
 * @returns {{ a: string, b: string } | null} `null` when malformed
 */
export function parsePairCursor(cursor) {
  const parts = cursor.split(':');
  if (parts.length !== 2 || !parts.every(isIdentifier)) {
    return null;
  }
  const [a, b] = parts;
  return compareCodePoints(a, b) < 0 ? { a, b } : null;
}

/** Formats the cursor designating a pair. */
export function pairCursorOf(pair) {
  return `${pair.a}:${pair.b}`;
}

/**
 * The pair view of the response.
 * @param {DuplicatePair} pair
 * @returns {{ contact_ids: string[], score: number, level: string, reasons: string[] }}
 */
export function duplicatePairView(pair) {
  return { contact_ids: [pair.a, pair.b], score: pair.score, level: pair.level, reasons: [...pair.reasons] };
}
