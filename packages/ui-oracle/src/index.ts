// @bench/ui-oracle — UI oracle of the sans-filet experiment (docs/sans-filet/conception.md, lot B).
export {
  UI_MAP_SCHEMA,
  UI_PERIOD_COUNT,
  UI_REVISION_COUNT,
  UI_V2_KEYS,
  UI_V2_OPERATIONS,
  UI_V2_PERIOD,
  uiMap,
  uiOperationsAt,
  uiRetiredScreens,
  uiTopicOperations,
  uiViewFor,
} from './ui-map.js'
export type {
  UiAccessStep,
  UiField,
  UiFormStep,
  UiFormat,
  UiFormats,
  UiInputType,
  UiMap,
  UiOperation,
  UiPage,
  UiResult,
  UiResultField,
  UiResultTable,
  UiRetiredScreen,
  UiView,
} from './ui-map.js'
export { formatValue, inputText, normalizeText, parseValue } from './formats.js'
export { compareResult, errorCode, errorMessage } from './compare.js'
export type { Difference, RegionSnapshot, RegionTable } from './compare.js'
export { planStep } from './plan.js'
export type { StepPlan, UiSequence, UiStep, UnplayableReason } from './plan.js'
export { UI_DEFAULT_TIMEOUTS, checkRetiredScreens, playUiSequences } from './driver.js'
export type { PlayUiSequencesInput, UiTimeouts, UiVerdict } from './driver.js'
export { describeUiRevisionChange, renderUiDoc } from './doc.js'
