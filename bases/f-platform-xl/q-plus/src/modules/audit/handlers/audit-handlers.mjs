/**
 * Operation table of the audit module: one handler per documented operation (see
 * `operation-runner.mjs` for error handling and dirty marking).
 */
import { appendBatchService } from '../application/append-batch.mjs';
import { appendEventService } from '../application/append-event.mjs';
import { auditStatsService } from '../application/audit-stats.mjs';
import { countEventsService } from '../application/count-events.mjs';
import { exportEventsService } from '../application/export-events.mjs';
import { getEventService } from '../application/get-event.mjs';
import { placeHoldService } from '../application/place-hold.mjs';
import { purgeService } from '../application/purge-events.mjs';
import { releaseHoldService } from '../application/release-hold.mjs';
import { setRetentionService } from '../application/set-retention.mjs';
import { queryEventsService } from '../application/query-events.mjs';
import { verifyChainService } from '../application/verify-chain.mjs';
import { verifyLogService } from '../application/verify-log.mjs';
import { runAuditOperation } from './operation-runner.mjs';

/** Operation prefix of this module. */
export const AUDIT_MODULE_ID = 'audit';

/**
 * Every documented operation, its service and whether it writes.
 * @type {ReadonlyArray<{verb: string, service: Function, writes: boolean}>}
 */
export const AUDIT_OPERATIONS = Object.freeze([
  { verb: 'append', service: appendEventService, writes: true },
  { verb: 'append_batch', service: appendBatchService, writes: true },
  { verb: 'get', service: getEventService, writes: false },
  { verb: 'query', service: queryEventsService, writes: false },
  { verb: 'count', service: countEventsService, writes: false },
  { verb: 'export', service: exportEventsService, writes: false },
  { verb: 'verify', service: verifyLogService, writes: false },
  { verb: 'verify_chain', service: verifyChainService, writes: false },
  { verb: 'set_retention', service: setRetentionService, writes: true },
  { verb: 'purge', service: purgeService, writes: true },
  { verb: 'place_hold', service: placeHoldService, writes: true },
  { verb: 'release_hold', service: releaseHoldService, writes: true },
  { verb: 'stats', service: auditStatsService, writes: false },
]);

/**
 * Handler map `{ 'audit.<verb>': (args, request) => response }`.
 * @param {AuditRuntime} runtime
 * @returns {Record<string, (args: unknown, request: object) => object>}
 */
export function buildAuditHandlers(runtime) {
  return Object.fromEntries(AUDIT_OPERATIONS.map((operation) => [
    `${AUDIT_MODULE_ID}.${operation.verb}`,
    (args, request) => runAuditOperation(operation, runtime, args, request),
  ]));
}
