import type { Dsl, SensorAnswerInput, SensorScoreOutcome, WeightedSumRuleInput } from '../dsl'
import { test, expect } from '../fixed'
import { holds, painReplica } from './given'

// The score is obtained through the library's developer operation (T103 has no screen; a sensor's score is first shown by T131). The
// fixtures name the seeded Sensor `pain-24h`: each scenario uses a Sensor of its own reproducing it (catalogue §3.2, options scored by their
// published number through the seeded scales it links, skipped and not asked scoring 0), so that the rule declared here is never seen on the shared seeded Sensor by another
// scenario, and so that a Sensor "carrying no weighted-sum rule" is one no other scenario gave one.

/** The fixture rule: weight 1 on each of the three questions, declared range 0 to 12. */
const FIXTURE: WeightedSumRuleInput = {
  weights: [
    { question: 'frequency', weight: 1 },
    { question: 'severity', weight: 1 },
    { question: 'interference', weight: 1 },
  ],
  range: { min: 0, max: 12 },
}

/** A Sensor reproducing `pain-24h`, carrying the fixture weighted-sum rule. */
async function scorable(dsl: Dsl): Promise<string> {
  const sensor = await painReplica(dsl)
  expect(await dsl.developer.provisionWeightedSumRule(sensor, FIXTURE), 'the fixture weighted-sum rule is provisioned').toBeNull()
  return sensor
}

/** The contribution the outcome records for `question`. */
function contribution(outcome: SensorScoreOutcome, question: string) {
  return (outcome.questions ?? []).find((q) => q.question === question) ?? null
}

const NEVER_SO_NOT_ASKED: SensorAnswerInput[] = [
  { question: 'frequency', value: 'never' },
  { question: 'severity', status: 'not asked' },
  { question: 'interference', status: 'not asked' },
]

test('T103 AC1 Score a complete set of answers', async ({ dsl }) => {
  const sensor = await scorable(dsl)
  const outcome = await dsl.developer.scoreSensorAnswers(sensor, [
    { question: 'frequency', value: 'frequently' },
    { question: 'severity', value: 'severe' },
    { question: 'interference', value: 'somewhat' },
  ])
  expect(outcome.error, 'the score is computed').toBeNull()
  expect(outcome.total, `Frequently (3) + Severe (3) + Somewhat (2), each weighted 1, read ${JSON.stringify(outcome)}`).toBe(8)
  if (outcome.range) expect(outcome.range, 'the outcome states the declared range').toEqual({ min: 0, max: 12 })
  expect(outcome.total! >= 0 && outcome.total! <= 12, `the total falls inside the declared range 0 to 12, read ${outcome.total}`).toBe(true)
})

test('T103 AC2 A question not asked is not a zero answer', async ({ dsl }) => {
  const sensor = await scorable(dsl)
  const notAsked = await dsl.developer.scoreSensorAnswers(sensor, NEVER_SO_NOT_ASKED)
  expect(notAsked.error, 'the score is computed').toBeNull()
  for (const q of ['severity', 'interference']) {
    const c = contribution(notAsked, q)
    expect([c?.score, c?.status], `${q} contributes 0, recorded as not asked, read ${JSON.stringify(c)}`).toEqual([0, 'not asked'])
  }
  expect(notAsked.total, `the total is 0, read ${JSON.stringify(notAsked)}`).toBe(0)
  const lowest = await dsl.developer.scoreSensorAnswers(sensor, [
    { question: 'frequency', value: 'never' },
    { question: 'severity', value: 'none' },
    { question: 'interference', value: 'not-at-all' },
  ])
  expect(
    ['severity', 'interference'].map((q) => contribution(lowest, q)?.status),
    `answered with their lowest option, the same questions are recorded as answered, which tells them apart, read ${JSON.stringify(lowest)}`,
  ).toEqual(['answered', 'answered'])
})

test('T103 AC3 Declare the scoring rule of a Sensor', async ({ dsl }) => {
  const sensor = await painReplica(dsl)
  const refused = await dsl.developer.scoreSensorAnswers(sensor, NEVER_SO_NOT_ASKED)
  expect(refused.error, 'with no weighted-sum rule, the score is refused').toBeTruthy()
  expect(refused.total, 'and no score is returned').toBeNull()
  expect(await dsl.developer.provisionWeightedSumRule(sensor, FIXTURE), 'a developer operation provisions the fixture rule').toBeNull()
  const scored = await dsl.developer.scoreSensorAnswers(sensor, NEVER_SO_NOT_ASKED)
  expect([scored.error, scored.total], `the Sensor becomes scorable, read ${JSON.stringify(scored)}`).toEqual([null, 0])
  // not observable: "no application release was needed" - the suite runs against one build; the rule was provisioned while it ran
})

test('T103 AC4 Answers that do not match the Sensor', async ({ dsl }) => {
  const sensor = await scorable(dsl)
  const outcome = await dsl.developer.scoreSensorAnswers(sensor, [
    { question: 'frequency', value: 'frequently' },
    { question: 'severity', value: 'severe' },
    { question: 'swelling', value: 'frequently' },
  ])
  expect(holds(outcome.error, 'swelling'), `the computation is refused, naming swelling, read "${outcome.error}"`).toBe(true)
  expect([outcome.total, outcome.questions], 'no partial score is returned').toEqual([null, null])
})
