import * as inventory from '../modules/inventory/index.mjs'
import * as imports from '../modules/imports/index.mjs'
import * as support from '../modules/support/index.mjs'
import * as notifications from '../modules/notifications/index.mjs'
import * as ledger from '../modules/ledger/index.mjs'
import * as audit from '../modules/audit/index.mjs'
import * as staff from '../modules/staff/index.mjs'
import * as settings from '../modules/settings/index.mjs'
import * as crm from '../modules/crm/index.mjs'
import * as reports from '../modules/reports/index.mjs'

/**
 * Registre statique des modules de fond présents dans src/modules/
 * (pas d'import dynamique). Pour brancher un module, ajouter son import
 * d'espace de noms et sa ligne au registre, par exemple :
 *
 *     import * as inventory from '../modules/inventory/index.mjs'
 *     ...
 *     { id: 'inventory', createModule: inventory.createModule },
 *
 * L'ordre des lignes est indifférent : l'application charge les modules
 * dans l'ordre de leurs dépendances (module-catalog.mjs).
 */

/**
 * @typedef {object} BackgroundModule instance rendue par createModule
 * @property {string} id
 * @property {Record<string, (args: unknown, request: object) => object>} handlers
 * @property {() => unknown} snapshot
 * @property {object} [api]
 */

/**
 * @typedef {object} ModuleRegistration
 * @property {string} id
 * @property {(context: object) => BackgroundModule} createModule
 */

/** @type {readonly ModuleRegistration[]} */
export const REGISTERED_MODULES = Object.freeze([
  { id: 'inventory', createModule: inventory.createModule },
  { id: 'imports', createModule: imports.createModule },
  { id: 'support', createModule: support.createModule },
  { id: 'notifications', createModule: notifications.createModule },
  { id: 'ledger', createModule: ledger.createModule },
  { id: 'audit', createModule: audit.createModule },
  { id: 'staff', createModule: staff.createModule },
  { id: 'settings', createModule: settings.createModule },
  { id: 'crm', createModule: crm.createModule },
  { id: 'reports', createModule: reports.createModule },
])
