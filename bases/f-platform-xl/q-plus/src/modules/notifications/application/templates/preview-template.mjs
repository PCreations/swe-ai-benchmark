import { requireShape } from '../../validation/argument-shape.mjs';
import { PREVIEW_SHAPE } from '../../validation/schemas/template-schemas.mjs';
import { EMAIL_CHANNEL } from '../../catalog/vocabulary.mjs';
import { translationIn } from '../../domain/templates/template-version.mjs';
import { chooseLocale } from '../../domain/sending/locale-choice.mjs';
import { renderTranslation } from '../../rendering/message-renderer.mjs';
import { adaptToChannel } from '../../rendering/channel-adapter.mjs';
import { success } from '../../format/envelopes.mjs';
import { templateOrNotFound, versionOrNotFound } from '../lookups.mjs';

/**
 * `notifications.preview` (§7.5): renders a template without recording
 * anything. Only the `locale` argument is considered (preferences are not
 * read); archived templates can be previewed.
 *
 * Controls: INVALID_ARGUMENT, NOT_FOUND (template), NOT_FOUND (version),
 * FAILED_PRECONDITION (rendering).
 *
 * @param {ServiceContext} context
 * @param {unknown} rawArgs
 * @returns {Record<string, unknown>}
 */
export function previewTemplate(context, rawArgs) {
  const args = requireShape(rawArgs, PREVIEW_SHAPE);
  const template = templateOrNotFound(context.repository.load(args.org), args.template_id);
  const version = versionOrNotFound(template, args.version);
  const choice = chooseLocale(version, args.locale);
  const channel = args.channel ?? EMAIL_CHANNEL;
  const content = adaptToChannel(channel, renderTranslation(translationIn(version, choice.locale), args.vars));
  return success({
    template_id: template.template_id,
    version: version.version,
    locale: choice.locale,
    fallback: choice.fallback,
    channel,
    subject: content.subject,
    body: content.body,
  });
}
