import { TemplateSyntaxError } from './syntax-error.mjs';
import { literalNode } from './template-nodes.mjs';
import { scanPlaceholders } from './placeholder-scanner.mjs';
import { parsePlaceholderSpec } from './placeholder-grammar.mjs';

/**
 * Template text parser: scanner (§4.1) plus specification parser (§4.2,
 * §4.3). The result is reused by the renderer.
 */

/**
 * Parses a template text, throwing {@link TemplateSyntaxError} when it is
 * invalid.
 * @param {string} text
 * @returns {readonly TemplateNode[]}
 */
export function parseTemplateText(text) {
  const nodes = scanPlaceholders(text).map((piece) => (
    piece.kind === 'literal' ? literalNode(piece.text) : parsePlaceholderSpec(piece.spec)
  ));
  return Object.freeze(nodes);
}

/**
 * Parses a text, answering `undefined` instead of throwing when it is
 * invalid.
 * @param {string} text
 * @returns {readonly TemplateNode[]|undefined}
 */
export function tryParseTemplateText(text) {
  try {
    return parseTemplateText(text);
  } catch (error) {
    if (error instanceof TemplateSyntaxError) return undefined;
    throw error;
  }
}
