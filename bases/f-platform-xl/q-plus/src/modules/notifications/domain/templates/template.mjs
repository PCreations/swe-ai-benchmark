/**
 * Template aggregate (§3.1): identifier, immutable category, archive flag
 * and the list of versions numbered 1, 2, 3… without gap. The last version
 * is the current one.
 *
 * @typedef {object} Template
 * @property {string} template_id
 * @property {string} category
 * @property {boolean} archived
 * @property {TemplateVersion[]} versions
 */

/**
 * @param {string} templateId
 * @param {string} category
 * @returns {Template}
 */
export function createTemplate(templateId, category) {
  return { template_id: templateId, category, archived: false, versions: [] };
}

/**
 * Current version number; 0 for a template that does not exist yet.
 * @param {Template|undefined} template
 * @returns {number}
 */
export function currentVersionNumber(template) {
  return template === undefined ? 0 : template.versions.length;
}

/**
 * @param {Template} template
 * @returns {TemplateVersion}
 */
export function currentVersion(template) {
  return template.versions[template.versions.length - 1];
}

/**
 * @param {Template} template
 * @param {number} number
 * @returns {TemplateVersion|undefined}
 */
export function versionNumbered(template, number) {
  return template.versions[number - 1];
}

/**
 * @param {Template} template
 * @param {TemplateVersion} version must be numbered current + 1
 */
export function appendVersion(template, version) {
  template.versions.push(version);
}

/**
 * Archives a template, definitively.
 * @param {Template} template
 */
export function archive(template) {
  template.archived = true;
}
