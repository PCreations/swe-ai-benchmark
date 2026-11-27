import { failedPrecondition } from '../../errors/notification-error.mjs';
import { requireShape } from '../../validation/argument-shape.mjs';
import { ARCHIVE_TEMPLATE_SHAPE } from '../../validation/schemas/template-schemas.mjs';
import { archive } from '../../domain/templates/template.mjs';
import { success } from '../../format/envelopes.mjs';
import { toArchiveView } from '../../format/template-views.mjs';
import { persistOrg } from '../service-context.mjs';
import { templateOrNotFound } from '../lookups.mjs';

/**
 * `notifications.archive_template` (§7.4). Controls: INVALID_ARGUMENT,
 * NOT_FOUND, FAILED_PRECONDITION (already archived).
 *
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function archiveTemplate(context, rawArgs) {
  const args = requireShape(rawArgs, ARCHIVE_TEMPLATE_SHAPE);
  const state = context.repository.load(args.org);
  const template = templateOrNotFound(state, args.template_id);
  if (template.archived) throw failedPrecondition('template already archived');
  archive(template);
  persistOrg(context, args.org, state);
  return success(toArchiveView(template));
}
