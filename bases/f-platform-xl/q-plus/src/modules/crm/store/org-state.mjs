/**
 * The data of one organisation (doc §1): companies, contacts, deals, activities and the
 * activity sequence counter. Everything is keyed by caller identifiers in `Map`s, so any
 * identifier (including `__proto__`) is an ordinary key.
 */

/**
 * Aggregate of one organisation. Reads never modify it; writes are only issued by the
 * application services once every check has passed.
 */
export class OrgState {
  constructor() {
    /** @type {Map<string, CompanyRecord>} */
    this.companies = new Map();
    /** @type {Map<string, ContactRecord>} */
    this.contacts = new Map();
    /** @type {Map<string, DealRecord>} */
    this.deals = new Map();
    /** @type {Map<string, ActivityRecord>} */
    this.activities = new Map();
    /** Last sequence number handed out (0 when no activity was ever created). */
    this.activitySeq = 0;
  }

  /** @param {string} companyId @returns {CompanyRecord | undefined} */
  findCompany(companyId) {
    return this.companies.get(companyId);
  }

  /** @param {string} contactId @returns {ContactRecord | undefined} */
  findContact(contactId) {
    return this.contacts.get(contactId);
  }

  /** @param {string} dealId @returns {DealRecord | undefined} */
  findDeal(dealId) {
    return this.deals.get(dealId);
  }

  /** @param {string} activityId @returns {ActivityRecord | undefined} */
  findActivity(activityId) {
    return this.activities.get(activityId);
  }

  /**
   * The company carrying a domain, if any (domains are unique).
   * @param {string} domain
   * @returns {CompanyRecord | undefined}
   */
  companyWithDomain(domain) {
    return [...this.companies.values()].find((company) => company.domain === domain);
  }

  /** @returns {ContactRecord[]} every contact, whatever its status */
  listContacts() {
    return [...this.contacts.values()];
  }

  /** @returns {DealRecord[]} every deal */
  listDeals() {
    return [...this.deals.values()];
  }

  /** @param {string} contactId @returns {DealRecord[]} deals carried by a contact */
  dealsOfContact(contactId) {
    return this.listDeals().filter((deal) => deal.contact_id === contactId);
  }

  /** @param {string} contactId @returns {ActivityRecord[]} activities of a contact */
  activitiesOfContact(contactId) {
    return [...this.activities.values()].filter((activity) => activity.contact_id === contactId);
  }

  /** @param {CompanyRecord} company */
  addCompany(company) {
    this.companies.set(company.company_id, company);
  }

  /** @param {ContactRecord} contact */
  addContact(contact) {
    this.contacts.set(contact.contact_id, contact);
  }

  /** @param {DealRecord} deal */
  addDeal(deal) {
    this.deals.set(deal.deal_id, deal);
  }

  /** @param {ActivityRecord} activity */
  addActivity(activity) {
    this.activities.set(activity.activity_id, activity);
  }

  /**
   * Hands out the next activity sequence number (never reused).
   * @returns {number}
   */
  allocateActivitySeq() {
    this.activitySeq += 1;
    return this.activitySeq;
  }
}
