/**
 * `audit.verify` (§6.7).
 */
import { checkStoredChain } from '../chain/stored-chain-check.mjs';
import { verifyResponse } from '../format/audit-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { VERIFY_SCHEMA } from '../validation/schemas/chain-schemas.mjs';
import { ensureSeqRange } from './range-guards.mjs';

/**
 * Verifies the stored chain within a seq range.
 * @param {AuditStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function verifyLogService(store, args) {
  const parsed = parseAuditArguments(args, VERIFY_SCHEMA);
  ensureSeqRange(parsed);
  const log = store.read(parsed.org);
  const result = checkStoredChain(log, { org: parsed.org, fromSeq: parsed.from_seq, toSeq: parsed.to_seq });
  return verifyResponse(result, log.headHash);
}
