/**
 * Field specifications: parser, presence rule, `null` rule and default.
 */

/**
 * @typedef {object} ArgumentField
 * @property {boolean} required  an absent field is an error
 * @property {boolean} nullable  `null` is accepted ("null permis")
 * @property {unknown} fallback  value of an absent optional field
 * @property {(value: unknown) => unknown} parse parser of a present, non-null value
 */

/**
 * @param {(value: unknown) => unknown} parse
 * @returns {ArgumentField}
 */
export function mandatory(parse) {
  return Object.freeze({ required: true, nullable: false, fallback: undefined, parse });
}

/**
 * Optional field, `null` refused; absent, it takes `fallback`.
 * @param {(value: unknown) => unknown} parse
 * @param {unknown} [fallback] undefined means "not supplied"
 * @returns {ArgumentField}
 */
export function optional(parse, fallback) {
  return Object.freeze({ required: false, nullable: false, fallback, parse });
}

/**
 * Optional field for which `null` is permitted.
 * @param {(value: unknown) => unknown} parse
 * @param {unknown} [fallback]
 * @returns {ArgumentField}
 */
export function optionalNullable(parse, fallback) {
  return Object.freeze({ required: false, nullable: true, fallback, parse });
}
