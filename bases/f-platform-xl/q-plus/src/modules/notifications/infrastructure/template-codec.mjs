import { compileTranslation } from '../domain/templates/template-version.mjs';

/**
 * JSON form of a template: the parsed nodes are not persisted, they are
 * rebuilt from the stored NFC texts when the state is reloaded.
 */

/**
 * @param {Template} template
 * @returns {object}
 */
export function encodeTemplate(template) {
  return {
    template_id: template.template_id,
    category: template.category,
    archived: template.archived,
    versions: template.versions.map((version) => ({
      version: version.version,
      default_locale: version.default_locale,
      translations: version.translations.map(({ locale, subject, body }) => ({ locale, subject, body })),
      created_at: version.created_at,
    })),
  };
}

/**
 * @param {any} encoded
 * @returns {Template}
 */
export function decodeTemplate(encoded) {
  return {
    template_id: encoded.template_id,
    category: encoded.category,
    archived: encoded.archived,
    versions: encoded.versions.map((version) => ({
      version: version.version,
      default_locale: version.default_locale,
      translations: version.translations.map(compileTranslation),
      created_at: version.created_at,
    })),
  };
}
