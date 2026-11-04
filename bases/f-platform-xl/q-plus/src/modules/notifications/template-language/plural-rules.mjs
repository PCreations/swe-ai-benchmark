import { trimAsciiSpaces } from '../shared/text-units.mjs';
import { TemplateSyntaxError } from './syntax-error.mjs';

/**
 * Parser of the `plural:` filter (§4.3):
 *
 *     plural:FORM;FORM;...      FORM = CATEGORY "=" TEXT
 *
 * The category is trimmed of U+0020, the text is kept verbatim (it may hold
 * `=` and `|`). Categories: one, many, other; `other` is mandatory.
 */

/** Prefix that introduces the plural filter. */
export const PLURAL_PREFIX = 'plural:';

/** Plural categories allowed in a template. */
export const PLURAL_CATEGORIES = Object.freeze(['one', 'many', 'other']);

/**
 * @param {string} filter the whole filter text, starting with `plural:`
 * @returns {{ kind: 'plural', forms: Record<string, string> }}
 */
export function parsePluralFilter(filter) {
  const forms = {};
  for (const chunk of filter.slice(PLURAL_PREFIX.length).split(';')) {
    const [category, text] = splitForm(chunk);
    if (Object.hasOwn(forms, category)) throw new TemplateSyntaxError(`repeated plural ${category}`);
    forms[category] = text;
  }
  if (!Object.hasOwn(forms, 'other')) throw new TemplateSyntaxError('plural without other');
  return { kind: 'plural', forms: Object.freeze(forms) };
}

/**
 * @param {string} chunk
 * @returns {[string, string]} category and text
 */
function splitForm(chunk) {
  const equals = chunk.indexOf('=');
  if (equals < 0) throw new TemplateSyntaxError('plural form without =');
  const category = trimAsciiSpaces(chunk.slice(0, equals));
  if (!PLURAL_CATEGORIES.includes(category)) throw new TemplateSyntaxError(`unknown plural ${category}`);
  return [category, chunk.slice(equals + 1)];
}
