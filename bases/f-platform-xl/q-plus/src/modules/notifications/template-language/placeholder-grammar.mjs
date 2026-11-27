import { trimAsciiSpaces } from '../shared/text-units.mjs';
import { TemplateSyntaxError } from './syntax-error.mjs';
import { PLAIN_FILTER, placeholderNode } from './template-nodes.mjs';
import { PLURAL_PREFIX, parsePluralFilter } from './plural-rules.mjs';

/**
 * Parser of a placeholder specification (§4.2):
 *
 *     specification = NAME | NAME "|" FILTER
 *
 * The specification is cut at the first `|`; name and filter are trimmed
 * of U+0020. Filter names are case sensitive.
 */

/** Variable name pattern (`VAR`). */
export const VARIABLE_NAME_PATTERN = /^[a-z][a-z0-9_]{0,31}$/;

/** Filters that take no parameter. */
export const SIMPLE_FILTERS = Object.freeze(['upper', 'lower', 'number', 'money', 'date']);

/**
 * @param {string} spec specification already trimmed by the scanner
 * @returns {PlaceholderNode}
 */
export function parsePlaceholderSpec(spec) {
  const bar = spec.indexOf('|');
  const name = bar < 0 ? spec : trimAsciiSpaces(spec.slice(0, bar));
  if (!VARIABLE_NAME_PATTERN.test(name)) throw new TemplateSyntaxError(`bad variable ${name}`);
  if (bar < 0) return placeholderNode(name, PLAIN_FILTER);
  return placeholderNode(name, parseFilter(trimAsciiSpaces(spec.slice(bar + 1))));
}

/**
 * @param {string} filter
 * @returns {FilterNode}
 */
function parseFilter(filter) {
  if (SIMPLE_FILTERS.includes(filter)) return Object.freeze({ kind: filter });
  if (filter.startsWith(PLURAL_PREFIX)) return Object.freeze(parsePluralFilter(filter));
  throw new TemplateSyntaxError(`unknown filter ${filter}`);
}
