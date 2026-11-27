/**
 * Company records (doc §3.1).
 *
 * A record is a plain JSON object whose fields are those of the documented view; it is stored
 * as is in the snapshot.
 */

/**
 * @typedef {object} CompanyRecord
 * @property {string} company_id
 * @property {string} name normalised text
 * @property {string | null} domain normalised company domain
 * @property {string} created_at
 * @property {string} updated_at
 */

/**
 * Creates a new company record.
 * @param {{ companyId: string, name: string, domain: string | null, at: string }} input
 * @returns {CompanyRecord}
 */
export function newCompanyRecord({ companyId, name, domain, at }) {
  return { company_id: companyId, name, domain, created_at: at, updated_at: at };
}

/** The `company` view returned by the operations. */
export function companyView(company) {
  return { ...company };
}

/**
 * Applies the provided changes of `crm.update_company`; `updated_at` always moves to `at`.
 * @param {CompanyRecord} company mutated in place
 * @param {{ name?: string, domain?: string | null }} changes only the provided fields
 * @param {string} at
 */
export function applyCompanyChanges(company, changes, at) {
  if (changes.name !== undefined) {
    company.name = changes.name;
  }
  if (changes.domain !== undefined) {
    company.domain = changes.domain;
  }
  company.updated_at = at;
}
