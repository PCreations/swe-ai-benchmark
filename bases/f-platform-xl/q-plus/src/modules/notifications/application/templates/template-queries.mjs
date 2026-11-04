import { requireShape } from '../../validation/argument-shape.mjs';
import { GET_TEMPLATE_SHAPE, LIST_TEMPLATES_SHAPE } from '../../validation/schemas/template-schemas.mjs';
import { compareByCodePoint } from '../../shared/text-units.mjs';
import { success } from '../../format/envelopes.mjs';
import { toTemplateDetail, toTemplateSummary } from '../../format/template-views.mjs';
import { templateOrNotFound, versionOrNotFound } from '../lookups.mjs';
import { cutPage } from '../page-cutter.mjs';

/**
 * Read-only template operations (§7.2, §7.3).
 */

/**
 * `notifications.get_template`. Controls: INVALID_ARGUMENT, NOT_FOUND
 * (template), NOT_FOUND (version).
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function getTemplate(context, rawArgs) {
  const args = requireShape(rawArgs, GET_TEMPLATE_SHAPE);
  const template = templateOrNotFound(context.repository.load(args.org), args.template_id);
  return success(toTemplateDetail(template, versionOrNotFound(template, args.version)));
}

/**
 * `notifications.list_templates`: by `template_id`, archived excluded
 * unless asked, keyset pagination.
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function listTemplates(context, rawArgs) {
  const args = requireShape(rawArgs, LIST_TEMPLATES_SHAPE);
  const state = context.repository.load(args.org);
  const matching = [...state.templates.values()]
    .filter((template) => args.category === undefined || template.category === args.category)
    .filter((template) => args.include_archived === true || !template.archived)
    .filter((template) => args.cursor === undefined || compareByCodePoint(template.template_id, args.cursor) > 0)
    .sort((left, right) => compareByCodePoint(left.template_id, right.template_id));
  const page = cutPage(matching, args.limit, (template) => template.template_id);
  return success({ items: page.items.map(toTemplateSummary), next_cursor: page.next_cursor });
}
