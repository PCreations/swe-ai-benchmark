/**
 * Field specifications: how an argument is parsed, whether it is required,
 * whether `null` is permitted and which default applies when it is absent.
 */

/**
 * @typedef {object} FieldSpec
 * @property {boolean} required   absent field is an error
 * @property {boolean} nullable   `null` is accepted as is ("null permis")
 * @property {unknown} fallback   value used when the optional field is absent
 * @property {(value: unknown) => unknown} parse  parser of a present, non-null value
 */

/**
 * A required field.
 * @param {(value: unknown) => unknown} parse
 * @returns {FieldSpec}
 */
export function requiredField(parse) {
  return Object.freeze({ required: true, nullable: false, fallback: undefined, parse });
}

/**
 * A required field for which `null` is permitted.
 * @param {(value: unknown) => unknown} parse
 * @returns {FieldSpec}
 */
export function requiredNullableField(parse) {
  return Object.freeze({ required: true, nullable: true, fallback: undefined, parse });
}

/**
 * An optional field; absent, it takes `fallback` (which may be `undefined`
 * to mean "no value", e.g. for filters).
 * @param {(value: unknown) => unknown} parse
 * @param {unknown} [fallback]
 * @returns {FieldSpec}
 */
export function optionalField(parse, fallback) {
  return Object.freeze({ required: false, nullable: false, fallback, parse });
}
