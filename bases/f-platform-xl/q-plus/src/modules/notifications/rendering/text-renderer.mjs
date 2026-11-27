import { FILTER_FUNCTIONS } from './filters.mjs';
import { variableValue } from './variable-values.mjs';

/**
 * Renders a parsed template text: literals and placeholder values are
 * concatenated in order; the first error stops the rendering.
 */

/**
 * @param {readonly object[]} nodes parsed text
 * @param {string} locale
 * @param {Readonly<Record<string, string|number>>} vars
 * @returns {string}
 */
export function renderNodes(nodes, locale, vars) {
  let output = '';
  for (const node of nodes) {
    output += node.kind === 'literal' ? node.text : renderPlaceholder(node, locale, vars);
  }
  return output;
}

/**
 * @param {{ name: string, filter: { kind: string } }} node
 * @param {string} locale
 * @param {Readonly<Record<string, string|number>>} vars
 * @returns {string}
 */
function renderPlaceholder(node, locale, vars) {
  const value = variableValue(vars, node.name);
  return FILTER_FUNCTIONS[node.filter.kind](value, node.name, locale, node.filter);
}
