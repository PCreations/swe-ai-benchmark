/**
 * Declarative description of one argument field.
 *
 * @typedef {object} FieldSpec
 * @property {string} name
 * @property {{ accepts: (value: unknown) => boolean, normalize?: Function, temporalKind?: string }} type
 * @property {boolean} required
 * @property {boolean} hasDefault
 * @property {unknown} defaultValue value used when the field is absent (null when no default)
 * @property {boolean} nullable « null permis »
 */

/** A mandatory field. */
export function requiredField(name, type) {
  return Object.freeze({ name, type, required: true, hasDefault: false, defaultValue: null, nullable: false });
}

/** An optional field; `defaultValue` applies when absent (null means no default). */
export function optionalField(name, type, defaultValue = null) {
  return Object.freeze({
    name,
    type,
    required: false,
    hasDefault: defaultValue !== null,
    defaultValue,
    nullable: false,
  });
}

/** An optional field for which an explicit null is accepted (« null permis »). */
export function nullableField(name, type) {
  return Object.freeze({ name, type, required: false, hasDefault: false, defaultValue: null, nullable: true });
}
