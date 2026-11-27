// @bench/scenario-en — read-only English overlay on the frozen French F-PLATFORM-NET scenario.
export { PERIOD_COUNT, sourceFingerprint, activeClauses, sourceClauses } from './source.js'
export type { Json, PlatformClause } from './source.js'
export {
  TranslationError,
  clauseClarificationsEn,
  clauseClarificationsMarkdownEn,
  clauseHeadlineEn,
  clauseTextEn,
  firstSentence,
  translatedClauseIds,
  verifyOverlay,
} from './clauses.js'
export type { ClarificationEn, OverlayProblem } from './clauses.js'
export { clauseExamplesEn, clauseOperations, currentExamplesEn, exampleBlock } from './examples.js'
export type { ExampleEn, OperationExamplesEn } from './examples.js'
export { activeClauseIds, diffPath, diffPeriods, routeKey, routesOfPeriod, stepKey, topicsOfPeriod } from './diff.js'
export type { DiffOptions, RequestDiff, RequestKind, RouteRef } from './diff.js'
export { DEFAULT_REQUEST_PATHS, isSingleStep, renderRequestEn } from './request.js'
export type { RequestOptions, RequestPaths } from './request.js'
export { OPENAPI_TEXT_KEYS, OPENAPI_TOPIC_TEXT_KEYS, openapiEn, openapiEnText, translateContractText } from './openapi.js'
export type { OpenapiEnOptions } from './openapi.js'
export { serviceNoteEn } from './service-note.js'
export type { ServiceNoteOptions } from './service-note.js'
export { LABELS_EN } from './labels.js'
export { SOFT_IDENTIFIERS, compareInvariants } from './fidelity.js'
export type { FidelityDifference } from './fidelity.js'
