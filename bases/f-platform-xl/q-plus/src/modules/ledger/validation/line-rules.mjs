/**
 * Shape rules of entry lines (§4.4): a list of 2 to 50 objects `{account, side, amount, label?}`.
 */
import { invalidArgument } from '../errors/ledger-error.mjs';
import { parseArguments } from './arg-parser.mjs';
import { accountCodeRule, enumRule, integerRule, textRule } from './rules.mjs';

/** Fewest lines of an entry. */
export const MIN_ENTRY_LINES = 2;

/** Most lines of an entry. */
export const MAX_ENTRY_LINES = 50;

/** Smallest amount of a line, in cents. */
export const MIN_LINE_AMOUNT = 1;

/** Largest amount of a line, in cents (one billion units). */
export const MAX_LINE_AMOUNT = 100_000_000_000;

/** The two sides of a line. */
export const LINE_SIDES = Object.freeze(['debit', 'credit']);

/** Schema of one line object. */
const LINE_SCHEMA = Object.freeze({
  required: {
    account: accountCodeRule,
    side: enumRule(LINE_SIDES),
    amount: integerRule(MIN_LINE_AMOUNT, MAX_LINE_AMOUNT),
  },
  optional: { label: textRule(0, 60) },
  defaults: { label: '' },
});

/**
 * Parses one line object.
 * @param {unknown} value
 * @returns {{account: string, side: string, amount: number, label: string}}
 */
export function parseLine(value) {
  const parsed = parseArguments(value, LINE_SCHEMA);
  return { account: parsed.account, side: parsed.side, amount: parsed.amount, label: parsed.label };
}

/**
 * Rule for the `lines` argument: a list of 2 to 50 well formed lines, order preserved.
 * @param {unknown} value
 * @returns {Array<{account: string, side: string, amount: number, label: string}>}
 */
export function linesRule(value) {
  if (!Array.isArray(value)) {
    throw invalidArgument('lines must be a list');
  }
  if (value.length < MIN_ENTRY_LINES || value.length > MAX_ENTRY_LINES) {
    throw invalidArgument('an entry has 2 to 50 lines');
  }
  return value.map((line) => parseLine(line));
}
