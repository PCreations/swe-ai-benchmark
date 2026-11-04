import { coversRequiredFields, mappingProfileView, newMappingProfile } from '../domain/mapping-profile.mjs';
import { ImportsErrorCode, importsSuccess } from '../errors/imports-error-codes.mjs';
import { foundOrReject, rejectImportWhen } from '../errors/imports-operation-error.mjs';
import { checkImportsArguments } from '../validation/imports-argument-schema.mjs';
import {
  CREATE_MAPPING_RULES,
  ImportsLimits,
  LIST_MAPPINGS_RULES,
  MAPPING_REFERENCE_RULES,
} from '../validation/imports-operation-schemas.mjs';
import { acceptMappingColumns, acceptMappingDefaults } from '../validation/mapping-validation.mjs';

/**
 * Mapping profile operations (doc §8.1 to §8.4).
 */

/**
 * @typedef {{ store: import('../state/imports-store.mjs').ImportsStore, gateway: import('../processing/inventory-gateway.mjs').InventoryGateway }} ImportsServices
 */

/**
 * `imports.create_mapping`
 * @param {ImportsServices} services
 * @param {unknown} args
 * @param {string} at
 * @returns {object}
 */
export function createMappingOperation({ store }, args, at) {
  const values = checkImportsArguments(args, CREATE_MAPPING_RULES);
  const columns = acceptMappingColumns(values.columns, values.target);
  const defaults = acceptMappingDefaults(values.defaults, values.target, values);
  const space = store.read(values.org);
  rejectImportWhen(space.findMapping(values.mapping_id) !== undefined, ImportsErrorCode.ALREADY_EXISTS);
  rejectImportWhen(!coversRequiredFields(values.target, columns, defaults), ImportsErrorCode.FAILED_PRECONDITION);
  rejectImportWhen(space.mappingCount() >= ImportsLimits.MAX_MAPPINGS_PER_ORG, ImportsErrorCode.RESOURCE_EXHAUSTED);
  const mapping = newMappingProfile(values, columns, defaults, at);
  store.write(values.org).saveMapping(mapping);
  store.committed();
  return importsSuccess({ mapping: mappingProfileView(mapping) });
}

/**
 * `imports.get_mapping`
 * @param {ImportsServices} services
 * @param {unknown} args
 * @returns {object}
 */
export function getMappingOperation({ store }, args) {
  const values = checkImportsArguments(args, MAPPING_REFERENCE_RULES);
  const mapping = foundOrReject(store.read(values.org).findMapping(values.mapping_id));
  return importsSuccess({ mapping: mappingProfileView(mapping) });
}

/**
 * `imports.list_mappings`
 * @param {ImportsServices} services
 * @param {unknown} args
 * @returns {object}
 */
export function listMappingsOperation({ store }, args) {
  const values = checkImportsArguments(args, LIST_MAPPINGS_RULES);
  const mappings = store.read(values.org).mappingsSorted(values.target);
  return importsSuccess({ mappings: mappings.map(mappingProfileView) });
}

/**
 * `imports.delete_mapping`
 * @param {ImportsServices} services
 * @param {unknown} args
 * @returns {object}
 */
export function deleteMappingOperation({ store }, args) {
  const values = checkImportsArguments(args, MAPPING_REFERENCE_RULES);
  const space = store.read(values.org);
  foundOrReject(space.findMapping(values.mapping_id));
  rejectImportWhen(space.mappingPendingUse(values.mapping_id), ImportsErrorCode.CONFLICT);
  space.removeMapping(values.mapping_id);
  store.committed();
  return importsSuccess({ mapping_id: values.mapping_id, deleted: true });
}
