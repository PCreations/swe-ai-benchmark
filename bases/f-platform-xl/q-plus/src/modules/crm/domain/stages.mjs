/**
 * The deal pipeline (doc §3.3): six stages in pipeline order, with their probability and nature.
 */

/**
 * @typedef {object} StageDefinition
 * @property {string} stage
 * @property {number} rank position in the pipeline (0 to 5)
 * @property {number} probabilityPct win probability in percent
 * @property {boolean} open whether the deal is still open at this stage
 */

/** @type {readonly StageDefinition[]} */
export const PIPELINE_STAGES = Object.freeze([
  Object.freeze({ stage: 'lead', rank: 0, probabilityPct: 10, open: true }),
  Object.freeze({ stage: 'qualified', rank: 1, probabilityPct: 25, open: true }),
  Object.freeze({ stage: 'proposal', rank: 2, probabilityPct: 50, open: true }),
  Object.freeze({ stage: 'negotiation', rank: 3, probabilityPct: 75, open: true }),
  Object.freeze({ stage: 'won', rank: 4, probabilityPct: 100, open: false }),
  Object.freeze({ stage: 'lost', rank: 5, probabilityPct: 0, open: false }),
]);

/** Names of the six stages, in pipeline order. */
export const STAGE_NAMES = Object.freeze(PIPELINE_STAGES.map((entry) => entry.stage));

/** Names of the four open stages, in pipeline order. */
export const OPEN_STAGE_NAMES = Object.freeze(PIPELINE_STAGES.filter((entry) => entry.open).map((entry) => entry.stage));

/** The final, definitive stage. */
export const WON_STAGE = 'won';

/** The closed but re-openable stage. */
export const LOST_STAGE = 'lost';

/** The default stage of a new deal. */
export const DEFAULT_STAGE = 'lead';

/** Reasons accepted when a deal is lost. */
export const LOST_REASONS = Object.freeze(['price', 'competitor', 'no_budget', 'no_decision', 'other']);

/**
 * Looks up a stage definition.
 * @param {string} stage one of {@link STAGE_NAMES}
 * @returns {StageDefinition}
 */
export function stageDefinition(stage) {
  return PIPELINE_STAGES.find((entry) => entry.stage === stage);
}

/** Rank of a stage in the pipeline. */
export function stageRank(stage) {
  return stageDefinition(stage).rank;
}

/** Win probability of a stage, in percent. */
export function stageProbability(stage) {
  return stageDefinition(stage).probabilityPct;
}

/** Tells whether a stage is open (lead to negotiation). */
export function isOpenStage(stage) {
  return stageDefinition(stage).open;
}
