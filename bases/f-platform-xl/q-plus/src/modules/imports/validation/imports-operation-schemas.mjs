import { DATE_FORMATS } from '../conversion/date-cells.mjs';
import { DECIMAL_SEPARATORS } from '../conversion/money-cells.mjs';
import { AUTO_DELIMITER, CSV_SEPARATORS } from '../csv/csv-characters.mjs';
import { IMPORT_STATUSES } from '../domain/import-status.mjs';
import { IMPORT_TARGETS } from '../targets/import-targets.mjs';
import { mandatoryField, optionalField } from './imports-argument-schema.mjs';
import { anyArray, anyBoolean, anyString, boundedInteger, importsIdentifier, oneOf } from './imports-field-checks.mjs';

/**
 * Field rules of the twelve operations (doc §8). Defaults are applied by
 * the validator; the element-level checks of `create_mapping` live in
 * mapping-validation.mjs.
 */

/** Documented limits of the operations. */
export const ImportsLimits = Object.freeze({
  MAX_CONTENT_CODE_POINTS: 200_000,
  MAX_DATA_RECORDS: 5_000,
  MAX_MAPPINGS_PER_ORG: 50,
  MAX_MAPPING_COLUMNS: 30,
  MAX_MAPPING_DEFAULTS: 30,
  MAX_SOURCE_LENGTH: 64,
  FIRST_ERRORS: 10,
});

const orgAndImport = { org: mandatoryField(importsIdentifier), import_id: mandatoryField(importsIdentifier) };
const orgAndMapping = { org: mandatoryField(importsIdentifier), mapping_id: mandatoryField(importsIdentifier) };

/** `imports.create_mapping` */
export const CREATE_MAPPING_RULES = Object.freeze({
  ...orgAndMapping,
  target: mandatoryField(oneOf(IMPORT_TARGETS)),
  columns: mandatoryField(anyArray),
  defaults: optionalField(anyArray, []),
  decimal_separator: optionalField(oneOf(DECIMAL_SEPARATORS), '.'),
  date_format: optionalField(oneOf(DATE_FORMATS), 'iso'),
});

/** `imports.get_mapping`, `imports.delete_mapping` */
export const MAPPING_REFERENCE_RULES = Object.freeze({ ...orgAndMapping });

/** `imports.list_mappings` */
export const LIST_MAPPINGS_RULES = Object.freeze({
  org: mandatoryField(importsIdentifier),
  target: optionalField(oneOf(IMPORT_TARGETS)),
});

/** `imports.upload` */
export const UPLOAD_RULES = Object.freeze({
  ...orgAndImport,
  target: mandatoryField(oneOf(IMPORT_TARGETS)),
  content: mandatoryField(anyString),
  delimiter: optionalField(oneOf([AUTO_DELIMITER, ...CSV_SEPARATORS]), AUTO_DELIMITER),
  has_header: optionalField(anyBoolean, true),
});

/** `imports.get_import`, `imports.cancel` */
export const IMPORT_REFERENCE_RULES = Object.freeze({ ...orgAndImport });

/** `imports.list_imports` */
export const LIST_IMPORTS_RULES = Object.freeze({
  org: mandatoryField(importsIdentifier),
  status: optionalField(oneOf(IMPORT_STATUSES)),
  target: optionalField(oneOf(IMPORT_TARGETS)),
  limit: optionalField(boundedInteger(1, 100), 20),
  cursor: optionalField(importsIdentifier),
});

/** `imports.preview` */
export const PREVIEW_RULES = Object.freeze({
  ...orgAndImport,
  limit: optionalField(boundedInteger(1, 50), 5),
});

/** `imports.validate` */
export const VALIDATE_RULES = Object.freeze({
  ...orgAndImport,
  mapping_id: mandatoryField(importsIdentifier),
});

/** `imports.apply` */
export const APPLY_RULES = Object.freeze({
  ...orgAndImport,
  mode: optionalField(oneOf(['atomic', 'partial']), 'atomic'),
});

/** `imports.errors` */
export const ERRORS_RULES = Object.freeze({
  ...orgAndImport,
  offset: optionalField(boundedInteger(0, 1_000_000), 0),
  limit: optionalField(boundedInteger(1, 500), 100),
  format: optionalField(oneOf(['json', 'csv']), 'json'),
});
