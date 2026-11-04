/**
 * Entry lines (§3.2): `account`, `side`, `amount`, `label`. Line numbers are positional and are
 * computed when rendering.
 */

/**
 * @typedef {object} LineRecord
 * @property {string} account
 * @property {'debit'|'credit'} side
 * @property {number} amount
 * @property {string} label
 */

/**
 * Copies a parsed line into a stored record.
 * @param {{account: string, side: string, amount: number, label: string}} input
 * @returns {LineRecord}
 */
export function createLineRecord(input) {
  return { account: input.account, side: input.side, amount: input.amount, label: input.label };
}

/**
 * @param {'debit'|'credit'} side
 * @returns {'debit'|'credit'}
 */
export function oppositeSide(side) {
  return side === 'debit' ? 'credit' : 'debit';
}

/**
 * Same line with the side inverted (reversal, §4.8).
 * @param {LineRecord} line
 * @returns {LineRecord}
 */
export function invertLine(line) {
  return { ...createLineRecord(line), side: oppositeSide(line.side) };
}

/**
 * Contribution of a line to a balance: positive on the debit side (§2.4).
 * @param {LineRecord} line
 * @returns {number}
 */
export function signedAmountOf(line) {
  return line.side === 'debit' ? line.amount : -line.amount;
}

/**
 * Debit column value of a line (the amount or 0).
 * @param {LineRecord} line
 * @returns {number}
 */
export function debitAmountOf(line) {
  return line.side === 'debit' ? line.amount : 0;
}

/**
 * Credit column value of a line (the amount or 0).
 * @param {LineRecord} line
 * @returns {number}
 */
export function creditAmountOf(line) {
  return line.side === 'credit' ? line.amount : 0;
}

/**
 * Whether one of the lines targets the account.
 * @param {LineRecord[]} lines
 * @param {string} code
 * @returns {boolean}
 */
export function linesTouchAccount(lines, code) {
  return lines.some((line) => line.account === code);
}

/**
 * Distinct account codes used by lines, in first-use order.
 * @param {LineRecord[]} lines
 * @returns {string[]}
 */
export function accountsOfLines(lines) {
  return [...new Set(lines.map((line) => line.account))];
}
