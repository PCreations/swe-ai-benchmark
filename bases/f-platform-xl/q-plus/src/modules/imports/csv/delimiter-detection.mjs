import { AUTO_DELIMITER, CSV_SEPARATORS, QUOTE, isLineBreak } from './csv-characters.mjs';

/**
 * Separator detection on the first logical line (doc §5.1).
 */

/**
 * Index of the first character that is neither CR nor LF.
 * @param {string} text
 * @returns {number}
 */
function skipLeadingLineBreaks(text) {
  let index = 0;
  while (index < text.length && isLineBreak(text[index])) {
    index += 1;
  }
  return index;
}

/**
 * Counts `,`, `;` and tab outside quotes up to the first line break outside
 * quotes (each `"` toggles the quoted state).
 * @param {string} text BOM already removed
 * @returns {Map<string, number>}
 */
export function countSeparatorsOnFirstLine(text) {
  const counts = new Map(CSV_SEPARATORS.map((separator) => [separator, 0]));
  let quoted = false;
  for (let index = skipLeadingLineBreaks(text); index < text.length; index += 1) {
    const char = text[index];
    if (char === QUOTE) {
      quoted = !quoted;
    } else if (!quoted && isLineBreak(char)) {
      break;
    } else if (!quoted && counts.has(char)) {
      counts.set(char, counts.get(char) + 1);
    }
  }
  return counts;
}

/**
 * The most frequent separator; ties go to the first of `,` `;` tab; `,`
 * when none appears.
 * @param {string} text BOM already removed
 * @returns {string}
 */
export function detectSeparator(text) {
  const counts = countSeparatorsOnFirstLine(text);
  let best = CSV_SEPARATORS[0];
  for (const separator of CSV_SEPARATORS) {
    if (counts.get(separator) > counts.get(best)) {
      best = separator;
    }
  }
  return best;
}

/**
 * The separator in use: the requested one, or the detected one for `auto`.
 * @param {string} text BOM already removed
 * @param {string} requested `auto`, `,`, `;` or tab
 * @returns {string}
 */
export function chooseSeparator(text, requested) {
  return requested === AUTO_DELIMITER ? detectSeparator(text) : requested;
}
