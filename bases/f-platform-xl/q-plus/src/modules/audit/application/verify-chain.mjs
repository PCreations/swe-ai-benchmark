/**
 * `audit.verify_chain` (§6.8): checks a caller-supplied chain without reading the state.
 */
import { toChainRecords } from '../chain/chain-record.mjs';
import { checkRecordChain } from '../chain/record-chain-check.mjs';
import { verifyChainResponse } from '../format/audit-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { VERIFY_CHAIN_SCHEMA } from '../validation/schemas/chain-schemas.mjs';

/**
 * Verifies the supplied records.
 * @param {unknown} _store unused: the state is not read
 * @param {unknown} args
 * @returns {object}
 */
export function verifyChainService(_store, args) {
  const parsed = parseAuditArguments(args, VERIFY_CHAIN_SCHEMA);
  const context = { org: parsed.org, expectedPrevHash: parsed.expected_prev_hash };
  return verifyChainResponse(checkRecordChain(toChainRecords(parsed.records), context));
}
