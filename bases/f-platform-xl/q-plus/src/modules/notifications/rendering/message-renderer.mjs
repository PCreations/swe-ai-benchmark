import { renderNodes } from './text-renderer.mjs';

/**
 * Renders a translation: the subject before the body (§5), so that the
 * first error met in reading order is the one reported.
 *
 * @typedef {{ locale: string, subjectNodes: readonly object[], bodyNodes: readonly object[] }} CompiledTranslation
 * @typedef {{ subject: string, body: string }} RenderedMessage
 */

/**
 * @param {CompiledTranslation} translation
 * @param {Readonly<Record<string, string|number>>} vars
 * @returns {RenderedMessage}
 */
export function renderTranslation(translation, vars) {
  const subject = renderNodes(translation.subjectNodes, translation.locale, vars);
  const body = renderNodes(translation.bodyNodes, translation.locale, vars);
  return { subject, body };
}
