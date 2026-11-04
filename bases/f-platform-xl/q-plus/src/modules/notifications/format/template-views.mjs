import { currentVersion } from '../domain/templates/template.mjs';
import { versionLocales } from '../domain/templates/template-version.mjs';

/**
 * Views of templates (§7).
 */

/**
 * Template summary: `{ template_id, category, version, default_locale,
 * locales, archived }` for the current version.
 * @param {Template} template
 * @returns {Record<string, unknown>}
 */
export function toTemplateSummary(template) {
  const version = currentVersion(template);
  return {
    template_id: template.template_id,
    category: template.category,
    version: version.version,
    default_locale: version.default_locale,
    locales: versionLocales(version),
    archived: template.archived,
  };
}

/**
 * `upsert_template` body.
 * @param {Template} template
 * @param {boolean} created
 * @returns {Record<string, unknown>}
 */
export function toUpsertView(template, created) {
  const version = currentVersion(template);
  return {
    template_id: template.template_id,
    version: version.version,
    category: template.category,
    default_locale: version.default_locale,
    locales: versionLocales(version),
    created,
  };
}

/**
 * `get_template` body for a given version; texts are not rendered.
 * @param {Template} template
 * @param {TemplateVersion} version
 * @returns {Record<string, unknown>}
 */
export function toTemplateDetail(template, version) {
  return {
    template_id: template.template_id,
    category: template.category,
    archived: template.archived,
    version: version.version,
    latest_version: currentVersion(template).version,
    default_locale: version.default_locale,
    translations: version.translations.map(({ locale, subject, body }) => ({ locale, subject, body })),
    created_at: version.created_at,
  };
}

/**
 * `archive_template` body.
 * @param {Template} template
 * @returns {Record<string, unknown>}
 */
export function toArchiveView(template) {
  return { template_id: template.template_id, archived: true, version: currentVersion(template).version };
}
