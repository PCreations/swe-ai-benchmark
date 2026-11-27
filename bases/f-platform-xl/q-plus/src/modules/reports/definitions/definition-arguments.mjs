import { requireArgument } from '../shared/reports-error.mjs';
import { REPORT_NAMES, reportDescriptorNamed } from '../reports/report-registry.mjs';
import { nullableField, optionalField, requiredField } from '../validation/field-schema.mjs';
import { validateObject } from '../validation/object-validator.mjs';
import { validateReportParams } from '../validation/report-call.mjs';
import {
  BOOLEAN_TYPE,
  DEFINITION_ID_TYPE,
  enumType,
  INSTANT_TYPE,
  OBJECT_TYPE,
  ORG_TYPE,
  STRING_TYPE,
} from '../validation/scalar-types.mjs';
import { normalizeTitle } from '../validation/title.mjs';

/** Validation of `reports.save_definition` arguments (doc §6.1). */

export const REPORT_NAME_TYPE = enumType(REPORT_NAMES);
export const SCHEDULE_EVERY_TYPE = enumType(['day', 'week', 'month']);

export const SAVE_DEFINITION_SPECS = Object.freeze([
  requiredField('org', ORG_TYPE),
  requiredField('definition_id', DEFINITION_ID_TYPE),
  requiredField('report', REPORT_NAME_TYPE),
  requiredField('params', OBJECT_TYPE),
  optionalField('title', STRING_TYPE),
  nullableField('schedule', OBJECT_TYPE),
  optionalField('replace', BOOLEAN_TYPE, false),
]);

export const SCHEDULE_SPECS = Object.freeze([
  requiredField('every', SCHEDULE_EVERY_TYPE),
  requiredField('start', INSTANT_TYPE),
]);

/**
 * Validates a schedule object (null when absent or null).
 * @returns {{ every: string, start: string } | null}
 */
export function validateSchedule(schedule) {
  if (schedule === null) return null;
  const { values } = validateObject(schedule, SCHEDULE_SPECS);
  return { every: values.every, start: values.start };
}

/** Normalized title, defaulting to the definition identifier. */
export function definitionTitle(rawTitle, definitionId) {
  if (rawTitle === null) return definitionId;
  const title = normalizeTitle(rawTitle);
  requireArgument(title !== null);
  return title;
}

/**
 * Step 1 of save_definition: shape of every argument, params included.
 * Business checks of the report are not done here.
 * @returns {{ org: string, replace: boolean, input: DefinitionInput }}
 */
export function validateSaveDefinition(args) {
  const { values } = validateObject(args, SAVE_DEFINITION_SPECS);
  validateReportParams(reportDescriptorNamed(values.report), values.params);
  return {
    org: values.org,
    replace: values.replace,
    input: {
      definition_id: values.definition_id,
      report: values.report,
      title: definitionTitle(values.title, values.definition_id),
      params: values.params,
      schedule: validateSchedule(values.schedule),
    },
  };
}
