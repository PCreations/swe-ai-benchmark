import { mandatory } from '../argument-shape.mjs';
import { ARG } from '../field-catalog.mjs';
import { isTranslationList } from '../translation-check.mjs';

/**
 * Argument shapes of the template operations (§7.1 to §7.5).
 */

/** `notifications.upsert_template` */
export const UPSERT_TEMPLATE_SHAPE = Object.freeze({
  org: ARG.id,
  template_id: ARG.id,
  category: ARG.category,
  default_locale: ARG.locale,
  translations: mandatory(isTranslationList),
  expected_version: ARG.optionalExpectedVersion,
});

/** `notifications.get_template` */
export const GET_TEMPLATE_SHAPE = Object.freeze({
  org: ARG.id,
  template_id: ARG.id,
  version: ARG.optionalVersion,
});

/** `notifications.list_templates` */
export const LIST_TEMPLATES_SHAPE = Object.freeze({
  org: ARG.id,
  category: ARG.optionalCategory,
  include_archived: ARG.optionalBoolean,
  cursor: ARG.optionalId,
  limit: ARG.optionalLimit,
});

/** `notifications.archive_template` */
export const ARCHIVE_TEMPLATE_SHAPE = Object.freeze({
  org: ARG.id,
  template_id: ARG.id,
});

/** `notifications.preview` */
export const PREVIEW_SHAPE = Object.freeze({
  org: ARG.id,
  template_id: ARG.id,
  vars: ARG.vars,
  locale: ARG.optionalLocale,
  channel: ARG.optionalChannel,
  version: ARG.optionalVersion,
});
