/**
 * Nodes of a parsed template text. A text is a list of literal nodes and
 * placeholder nodes, rendered in order.
 *
 * @typedef {{ kind: 'literal', text: string }} LiteralNode
 * @typedef {{ one?: string, many?: string, other: string }} PluralForms
 * @typedef {{ kind: 'plain' } | { kind: 'upper' } | { kind: 'lower' } | { kind: 'number' }
 *   | { kind: 'money' } | { kind: 'date' } | { kind: 'plural', forms: PluralForms }} FilterNode
 * @typedef {{ kind: 'placeholder', name: string, filter: FilterNode }} PlaceholderNode
 * @typedef {LiteralNode | PlaceholderNode} TemplateNode
 */

/** Filter applied when a placeholder names no filter. */
export const PLAIN_FILTER = Object.freeze({ kind: 'plain' });

/**
 * @param {string} text
 * @returns {LiteralNode}
 */
export function literalNode(text) {
  return Object.freeze({ kind: 'literal', text });
}

/**
 * @param {string} name
 * @param {FilterNode} filter
 * @returns {PlaceholderNode}
 */
export function placeholderNode(name, filter) {
  return Object.freeze({ kind: 'placeholder', name, filter });
}

/**
 * Names of the variables referenced by a parsed text, in order of use.
 * @param {readonly TemplateNode[]} nodes
 * @returns {string[]}
 */
export function referencedVariables(nodes) {
  return nodes.filter((node) => node.kind === 'placeholder').map((node) => node.name);
}
