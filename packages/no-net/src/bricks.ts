// The building blocks of the F-PLATFORM-NET bench, reused as they are. This single file imports them, by relative
// path from the `dist` of the packages: some of them are not re-exported by the index of @bench/activities, and this
// work package modifies no existing package.
export {
  PLATFORM_CLAUSES_IN_FORCE,
  generatePlatformTargetedSequences,
  renderPlatformPeriodDocs,
  platformTicketPath,
  PLATFORM_SPEC_PATH,
} from '../../scenario/dist/index.js'
export type { PlatformClause, PlatformTargetedSequence } from '../../scenario/dist/index.js'

export { launchClaudeCliPeriod, buildCandidateSessionEnv } from '../../agents/dist/index.js'
export type { ClaudeCliPeriodResult, ClaudeCliPeriodUsage } from '../../agents/dist/index.js'

export {
  provisionTrajectoryService,
  releaseTrajectoryService,
  resetTrajectoryService,
  startCandidateService,
  prepareCandidateServiceSession,
  CandidateServiceNotReadyError,
} from '../../activities/dist/candidate-service.js'
export type { CandidateService, TrajectoryService } from '../../activities/dist/candidate-service.js'

export { playPlatformNetControl, platformNetControlScores, platformNetQaReportText, PLATFORM_NET_SERVICE_START_CLAUSE } from '../../activities/dist/f-platform-net-gate.js'
export type { PlatformNetControlDetail, PlatformNetQaReportEntry } from '../../activities/dist/f-platform-net-gate.js'

export { renderPlatformNetPeriodDocs, platformNetFrozenRootDir, PLATFORM_NET_API_PATH, PLATFORM_NET_SERVICE_DOC_PATH } from '../../activities/dist/f-platform-net.js'
export { KafkaWireClient } from '../../activities/dist/kafka-wire.js'
export { clauseTextOfSpec, QA_REPORT_FILENAME } from '../../activities/dist/f-platform-qa-gate.js'
export { withMethodInstruction } from '../../activities/dist/pilot-arms.js'
export { NET_PRICE_TARIFFS, ledgerPriceOfSessions } from '../../activities/dist/f-platform-net-report.js'
export {
  buildTokenLedger,
  ensureTokenLedgerTables,
  isStreamJsonOutput,
  openOtlpCollector,
  persistTokenLedger,
  writeTelemetrySettings,
  TOKEN_LEDGER_STATUS_RECONCILED,
} from '../../activities/dist/token-ledger.js'
export { prepareCandidateSessionConfig } from '../../activities/dist/test-hook.js'
