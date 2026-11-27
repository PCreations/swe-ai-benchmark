import { trimAsciiSpaces } from '../shared/text-units.mjs';
import { TemplateSyntaxError } from './syntax-error.mjs';

/**
 * First stage of the parser (§4.1): cuts a text into literal pieces and
 * placeholder specifications, left to right. There is no escape: `{{`
 * always opens a placeholder, while a lone `}}` or `{` is literal.
 *
 * @typedef {{ kind: 'literal', text: string } | { kind: 'spec', spec: string }} ScannedPiece
 */

const OPEN = '{{';
const CLOSE = '}}';

/**
 * @param {string} text
 * @returns {ScannedPiece[]}
 */
export function scanPlaceholders(text) {
  const pieces = [];
  let position = 0;
  for (;;) {
    const open = text.indexOf(OPEN, position);
    if (open < 0) {
      pushLiteral(pieces, text.slice(position));
      return pieces;
    }
    pushLiteral(pieces, text.slice(position, open));
    const close = text.indexOf(CLOSE, open + OPEN.length);
    if (close < 0) throw new TemplateSyntaxError('unterminated placeholder');
    pieces.push({ kind: 'spec', spec: specificationBetween(text, open, close) });
    position = close + CLOSE.length;
  }
}

/**
 * @param {string} text
 * @param {number} open index of `{{`
 * @param {number} close index of `}}`
 * @returns {string}
 */
function specificationBetween(text, open, close) {
  const spec = trimAsciiSpaces(text.slice(open + OPEN.length, close));
  if (spec.includes(OPEN)) throw new TemplateSyntaxError('nested placeholder');
  return spec;
}

/**
 * @param {ScannedPiece[]} pieces
 * @param {string} text
 */
function pushLiteral(pieces, text) {
  if (text.length > 0) pieces.push({ kind: 'literal', text });
}
