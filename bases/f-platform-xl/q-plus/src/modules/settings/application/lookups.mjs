import { notFound } from '../errors/settings-error.mjs';

/**
 * Lookups that fail with `NOT_FOUND`.
 */

/**
 * @param {OrgSettings} state
 * @param {string} key
 * @returns {Definition}
 */
export function requireDefinition(state, key) {
  const definition = state.findDefinition(key);
  if (definition === undefined) throw notFound(`setting ${key} is not defined`);
  return definition;
}

/**
 * @param {OrgSettings} state
 * @param {string} name
 * @returns {Flag}
 */
export function requireFlag(state, name) {
  const flag = state.findFlag(name);
  if (flag === undefined) throw notFound(`flag ${name} is not defined`);
  return flag;
}
