import { conflict, failedPrecondition } from '../../errors/notification-error.mjs';
import { requireShape } from '../../validation/argument-shape.mjs';
import { UPSERT_TEMPLATE_SHAPE } from '../../validation/schemas/template-schemas.mjs';
import { createTemplate, currentVersionNumber, appendVersion } from '../../domain/templates/template.mjs';
import { createTemplateVersion } from '../../domain/templates/template-version.mjs';
import { success } from '../../format/envelopes.mjs';
import { toUpsertView } from '../../format/template-views.mjs';
import { persistOrg } from '../service-context.mjs';
import { assertTranslationSet, normalizeTranslations } from './translation-rules.mjs';

/**
 * `notifications.upsert_template` (§7.1): creates a template (version 1) or
 * appends a version containing exactly the given translations.
 *
 * Controls: INVALID_ARGUMENT, CONFLICT, FAILED_PRECONDITION (archived),
 * FAILED_PRECONDITION (category differs).
 *
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @param {{ at: string }} request
 * @returns {Record<string, unknown>}
 */
export function upsertTemplate(context, rawArgs, request) {
  const args = requireShape(rawArgs, UPSERT_TEMPLATE_SHAPE);
  assertTranslationSet(args.translations, args.default_locale);
  const state = context.repository.load(args.org);
  const existing = state.templates.get(args.template_id);
  assertUpsertAllowed(existing, args);
  const template = existing ?? createTemplate(args.template_id, args.category);
  appendVersion(template, createTemplateVersion({
    version: currentVersionNumber(existing) + 1,
    defaultLocale: args.default_locale,
    translations: normalizeTranslations(args.translations),
    at: request.at,
  }));
  state.templates.set(template.template_id, template);
  persistOrg(context, args.org, state);
  return success(toUpsertView(template, existing === undefined));
}

/**
 * Controls 2 to 4.
 * @param {Template|undefined} existing
 * @param {{ expected_version?: number, category: string }} args
 */
function assertUpsertAllowed(existing, args) {
  const current = currentVersionNumber(existing);
  if (args.expected_version !== undefined && args.expected_version !== current) {
    throw conflict(`expected version ${args.expected_version}, current ${current}`);
  }
  if (existing === undefined) return;
  if (existing.archived) throw failedPrecondition('template archived');
  if (existing.category !== args.category) throw failedPrecondition('category is immutable');
}
