import type { EditorialNode, LibraryModule } from '../dsl'
import { test, expect, alias } from '../fixed'
import { SEEDED_COMPOSITIONS, SEEDED_MODULE_NAMES } from './catalogue'
import { choiceQuestion, ownModule, ownSensor } from './given'

const INTRO: EditorialNode[] = [
  { role: 'title', text: 'Before you start' },
  { role: 'text', text: 'This questionnaire takes about five minutes.' },
]
const CLOSING: EditorialNode[] = [{ role: 'text', text: 'Thank you, your care team will read your answers.' }]

async function read(dsl: { developer: { module(name: string): Promise<LibraryModule | null> } }, name: string): Promise<LibraryModule> {
  const module = await dsl.developer.module(name)
  expect(module, `module ${name} is readable from the library`).not.toBeNull()
  return module as LibraryModule
}

test('T064 AC1 Add a PRO Module mixing question and editorial blocks', async ({ dsl }) => {
  const weight = await ownSensor(dsl, { label: 'Home weight' })
  const frequency = await ownSensor(dsl, { label: 'Nausea frequency', questions: [choiceQuestion()] })
  const name = await ownModule(dsl, [
    { kind: 'editorial', content: INTRO },
    { kind: 'question', sensor: weight.name, required: true },
    { kind: 'question', sensor: frequency.name, required: false },
    { kind: 'editorial', content: CLOSING },
  ])
  const module = await read(dsl, name)
  expect(module.channel).toBe('pro')
  expect(module.blocks.map((b) => [b.position, b.kind, b.sensor, b.required]), 'blocks in the declared order').toEqual([
    [0, 'editorial', null, null],
    [1, 'question', weight.name, true],
    [2, 'question', frequency.name, false],
    [3, 'editorial', null, null],
  ])
  expect(module.blocks[0].content).toEqual(INTRO)
  expect(module.blocks[3].content).toEqual(CLOSING)
  expect(await dsl.developer.sensor(weight.name), 'the pinned Sensor is unchanged').toEqual(weight)
  expect(await dsl.developer.sensor(frequency.name), 'the pinned Sensor is unchanged').toEqual(frequency)
})

test('T064 AC2 Composition honours the channel guard', async ({ dsl }) => {
  const weight = await ownSensor(dsl, { label: 'Home weight' })
  const lab = await ownSensor(dsl, { label: 'Neutrophil count', channel: 'bio' })
  const name = await ownModule(dsl, [{ kind: 'question', sensor: weight.name, required: true }])
  const before = await read(dsl, name)
  const otherChannel = await dsl.developer.addModuleBlock(name, { kind: 'question', sensor: lab.name, required: true })
  const missing = await dsl.developer.addModuleBlock(name, { kind: 'question', sensor: alias('No such sensor'), required: true })
  expect(otherChannel, 'a Sensor of another channel is rejected with a reason').toBeTruthy()
  expect(missing, 'a Sensor that does not exist is rejected with a reason').toBeTruthy()
  expect(otherChannel, `each reason states its own guard: "${otherChannel}" / "${missing}"`).not.toBe(missing)
  expect((await read(dsl, name)).blocks, 'the composition is unchanged').toEqual(before.blocks)
})

test('T064 AC3 Add a non-PRO Module as a collection set', async ({ dsl }) => {
  const anc = await ownSensor(dsl, { label: 'Neutrophil count', channel: 'bio' })
  const platelets = await ownSensor(dsl, { label: 'Platelet count', channel: 'bio' })
  const name = await ownModule(
    dsl,
    [
      { kind: 'question', sensor: anc.name, required: true },
      { kind: 'question', sensor: platelets.name, required: true },
    ],
    { label: 'Pre-cycle blood panel', channel: 'bio' },
  )
  const module = await read(dsl, name)
  expect(module.channel, 'a laboratory panel: the bio channel').toBe('bio')
  expect(module.blocks.map((b) => [b.kind, b.sensor])).toEqual([
    ['question', anc.name],
    ['question', platelets.name],
  ])
  expect(await dsl.developer.addModuleBlock(name, { kind: 'editorial', content: INTRO }), 'an editorial block is refused').toBeTruthy()
  expect((await read(dsl, name)).blocks.map((b) => b.kind), 'question blocks only').toEqual(['question', 'question'])
})

test("T064 AC4 A block is conditioned on a preceding block's answer", async ({ dsl }) => {
  const frequency = await ownSensor(dsl, { label: 'Nausea frequency', questions: [choiceQuestion('q1')] })
  const severity = await ownSensor(dsl, { label: 'Nausea severity', questions: [choiceQuestion('q1')] })
  const name = await ownModule(dsl, [{ kind: 'question', sensor: frequency.name, required: true }])
  const question = await dsl.developer.addModuleBlock(name, {
    kind: 'question',
    sensor: severity.name,
    required: true,
    condition: { source: { position: 0, question: 'q1' }, operator: 'equals', values: ['often'] },
  })
  expect(question, 'a later question block with a condition is accepted').toBeNull()
  const editorial = await dsl.developer.addModuleBlock(name, {
    kind: 'editorial',
    content: CLOSING,
    condition: { source: { position: 0, question: 'q1' }, operator: 'in', values: ['sometimes', 'often'] },
  })
  expect(editorial, 'a later editorial block with a condition is accepted').toBeNull()
  const blocks = (await read(dsl, name)).blocks
  expect(blocks[1].condition).toEqual({ sourcePosition: 0, sourceSensor: frequency.name, question: 'q1', operator: 'equals', values: ['often'] })
  expect(blocks[2].condition).toEqual({ sourcePosition: 0, sourceSensor: frequency.name, question: 'q1', operator: 'in', values: ['sometimes', 'often'] })
})

test('T064 AC5 A condition requires an answerable preceding question', async ({ dsl }) => {
  const frequency = await ownSensor(dsl, { label: 'Nausea frequency', questions: [choiceQuestion('q1')] })
  const name = await ownModule(dsl, [
    { kind: 'editorial', content: INTRO },
    { kind: 'question', sensor: frequency.name, required: true },
    { kind: 'editorial', content: CLOSING },
  ])
  const first = await dsl.developer.setModuleBlockCondition(name, 0, { source: { position: 1, question: 'q1' }, operator: 'equals', values: ['often'] })
  expect(first, 'a condition on the first block is rejected: no answerable question precedes it').toBeTruthy()
  const fromEditorial = await dsl.developer.setModuleBlockCondition(name, 2, { source: { position: 0 }, operator: 'equals', values: ['often'] })
  expect(fromEditorial, 'an editorial block is refused as the source of a condition').toBeTruthy()
  expect((await read(dsl, name)).blocks.map((b) => b.condition), 'no condition was recorded').toEqual([null, null, null])
})

test('T064 AC6 Retain immutable published revisions', async ({ dsl, fixed }) => {
  const dev = dsl.developer
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const weight = await ownSensor(dsl, { label: 'Home weight' })
  const pinned = await dev.publishSensorRevision(weight.name, 'Dr Ada Lovelace')
  const name = await ownModule(dsl, [{ kind: 'question', sensor: weight.name, required: true }])
  const first = await dev.publishModuleRevision(name, 'Dr Ada Lovelace')
  await fixed.clock.advance(24 * 60)
  await dev.publishSensorRevision(weight.name, 'Dr Grace Hopper')
  const second = await dev.publishModuleRevision(name, 'Dr Grace Hopper')
  expect(second, `two distinct revision numbers, read ${first} then ${second}`).not.toBe(first)

  const r1 = await dev.moduleRevision(name, first)
  const r2 = await dev.moduleRevision(name, second)
  expect(r1, `revision ${first} is retained`).not.toBeNull()
  expect(r2, `revision ${second} is retained`).not.toBeNull()
  expect([r1!.number, r1!.author]).toEqual([first, 'Dr Ada Lovelace'])
  expect([r2!.number, r2!.author]).toEqual([second, 'Dr Grace Hopper'])
  for (const r of [r1!, r2!]) expect(Number.isNaN(Date.parse(r.publishedAt)), `revision ${r.number} records its publication timestamp, read "${r.publishedAt}"`).toBe(false)
  expect(Date.parse(r2!.publishedAt) >= Date.parse(r1!.publishedAt), `published in order: ${r1!.publishedAt}, ${r2!.publishedAt}`).toBe(true)
  expect(r1!.definition.blocks[0].sensorRevision, 'revision 1 freezes the Sensor revision it pinned').toBe(pinned)
  expect(r2!.definition.blocks[0].sensorRevision, 'revision 2 freezes a Sensor revision too').not.toBeNull()

  const frozen = JSON.stringify(r1)
  expect(await dev.requestModuleRevisionChange(name, first, { blocks: [] }), 'altering a revision is refused').toBeTruthy()
  expect(JSON.stringify(await dev.moduleRevision(name, first)), 'the revision is unchanged').toBe(frozen)
  expect((await read(dsl, name)).lastRevision, 'superseded by the later one').toBe(second)
})

test('T064 AC7 A seeded Module is a draft and stays usable', async ({ dsl }) => {
  for (const name of SEEDED_MODULE_NAMES) {
    const module = await read(dsl, name)
    expect(module.status, `${name} is draft`).toBe('draft')
    expect(module.lastRevision, `${name} has no published revision`).toBeNull()
    const composition = SEEDED_COMPOSITIONS.find((c) => c.module === name)?.blocks ?? []
    expect(
      module.blocks.map((b) => [b.position, b.kind, b.sensor, b.required]),
      `${name}: its question blocks pin their Sensors`,
    ).toEqual(composition.map((b, i) => [i, 'question', b.sensor, b.required]))
    for (const block of module.blocks) expect(block.sensorRevision, `${name}: ${block.sensor} is pinned itself (it has no revision)`).toBeNull()
  }
})
