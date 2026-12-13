import type { LibraryProgramTemplate, LibraryRequest } from '../dsl'
import { test, expect } from '../fixed'
import { type ExpectedRequests, QOL_FOLLOWUP, SEEDED_TEMPLATES } from './catalogue'
import { fold, inDays } from './given'

async function qol(dsl: { developer: { programTemplate(name: string): Promise<LibraryProgramTemplate | null> } }): Promise<LibraryProgramTemplate> {
  const t = await dsl.developer.programTemplate(QOL_FOLLOWUP.name)
  expect(t, 'the Quality of Life follow-up program is in the library').not.toBeNull()
  return t as LibraryProgramTemplate
}

function checkRequests(requests: LibraryRequest[], expected: ExpectedRequests, where: string): void {
  expect(requests.map((r) => r.module), `${where}: requests in order`).toEqual(expected.modules)
  for (const r of requests) {
    const w = r.window
    const at = `${where}, ${r.module}`
    expect(inDays(w.open), `${at}: open shift in days, read ${JSON.stringify(w.open)}`).toBe(expected.open)
    expect(w.openingTime, `${at}: opens at 10:00`).toBe('10:00')
    expect(w.closingTime, `${at}: no closing time of day`).toBeNull()
    if ('atNextAtMost' in expected.close) {
      expect(w.close.kind, `${at}: closes at the next occurrence, read ${JSON.stringify(w.close)}`).toBe('at next')
      expect(w.close.kind === 'at next' ? inDays(w.close.atMost) : null, `${at}: at most ${expected.close.atNextAtMost} days, read ${JSON.stringify(w.close)}`).toBe(expected.close.atNextAtMost)
    } else {
      expect(w.close.kind, `${at}: closes at an offset, read ${JSON.stringify(w.close)}`).toBe('offset')
      expect(w.close.kind === 'offset' ? inDays(w.close.offset) : null, `${at}: ${expected.close.offset} days after the control point`).toBe(expected.close.offset)
    }
  }
}

const sameText = (actual: string | null, expected: string | null) => fold(actual ?? '') === fold(expected ?? '')

test('T068 AC1 The stored configuration is the reference one', async ({ dsl }) => {
  const t = await qol(dsl)
  expect(t.timeZone).toBe(QOL_FOLLOWUP.timeZone)
  expect(t.scenarios.map((s) => fold(s.name)), 'the four scenarios, in order').toEqual(QOL_FOLLOWUP.scenarios.map((s) => fold(s.name)))
  QOL_FOLLOWUP.scenarios.forEach((expected, i) => {
    const scenario = t.scenarios[i]
    const anchor = scenario.anchor
    expect(anchor.kind === 'patient event' ? [anchor.eventType, anchor.subType] : anchor, `${expected.name}: anchor`).toEqual([expected.anchor.eventType, expected.anchor.subType])
    expect(scenario.steps.map((s) => s.kind), `${expected.name}: steps`).toEqual(expected.steps.map((s) => s.kind))
    expected.steps.forEach((exp, j) => {
      const step = scenario.steps[j]
      const where = `${expected.name}, step ${j + 1}`
      expect(sameText(step.label, exp.label), `${where}: label "${exp.label ?? ''}", read "${step.label ?? ''}"`).toBe(true)
      if (exp.kind === 'explicit' && step.kind === 'explicit') {
        expect(step.controlPoints.map((p) => inDays(p.offset)), `${where}: control point offsets`).toEqual(exp.controlPoints.map((p) => p.offset))
        exp.controlPoints.forEach((cp, k) => {
          const point = step.controlPoints[k]
          expect(sameText(point.occurrenceName, cp.occurrenceName), `${where}: occurrence name "${cp.occurrenceName ?? ''}", read "${point.occurrenceName ?? ''}"`).toBe(true)
          checkRequests(point.requests, cp, `${where}, control point at day ${cp.offset}`)
        })
      } else if (exp.kind === 'periodic' && step.kind === 'periodic') {
        expect([inDays(step.every), inDays(step.lasts)], `${where}: every and lasts in days, read ${JSON.stringify([step.every, step.lasts])}`).toEqual([exp.every, exp.lasts])
        expect(step.startsAt === null || inDays(step.startsAt) === 0, `${where}: no start shift, read ${JSON.stringify(step.startsAt)}`).toBe(true)
        expect(step.until, `${where}: no ending event`).toBeNull()
        expect(sameText(step.controlPoint.occurrenceName, exp.occurrenceName), `${where}: occurrence name "${exp.occurrenceName}", read "${step.controlPoint.occurrenceName}"`).toBe(true)
        checkRequests(step.controlPoint.requests, exp, where)
      }
    })
  })
})

test('T068 AC2 What the program references exists', async ({ dsl }) => {
  const t = await qol(dsl)
  const requests = t.scenarios.flatMap((s) => s.steps.flatMap((step) => (step.kind === 'explicit' ? step.controlPoints.flatMap((p) => p.requests) : step.controlPoint.requests)))
  expect(requests.length, 'the program carries requests').toBeGreaterThan(0)
  for (const request of requests) {
    const module = await dsl.developer.module(request.module)
    expect(module, `module ${request.module} is seeded`).not.toBeNull()
    expect(module!.id, `the request on ${request.module} resolves to that seeded Module`).toBe(request.moduleId)
  }
})

test('T068 AC3 Seeding twice is harmless', async ({ dsl }) => {
  const dev = dsl.developer
  const snapshot = async () => ({
    templates: await Promise.all(SEEDED_TEMPLATES.map((t) => dev.programTemplate(t.name))),
    modules: await Promise.all(['Symptom questionnaire A', 'Symptom questionnaire B', 'Vital signs', 'Daily Living and Wellbeing Questionnaire (30 items)', 'Neurological screening'].map((m) => dev.module(m))),
  })
  const before = await snapshot()
  expect(await dev.runSeed(), 'the seed runs again and succeeds').toBeNull()
  const after = await snapshot()
  expect(after.templates, 'the Program Templates are unchanged, identities included').toEqual(before.templates)
  expect(after.modules, 'the Modules the program references are unchanged').toEqual(before.modules)
})

test('T068 AC4 The library lists them', async ({ dsl }) => {
  const library = await dsl.developer.programTemplateLibrary()
  for (const expected of SEEDED_TEMPLATES) {
    const rows = library.filter((t) => t.name === expected.name)
    expect(rows.length, `"${expected.name}" listed once under its own label, read ${rows.length}`).toBe(1)
    expect(sameText(rows[0].description, expected.description), `${expected.name}: description "${expected.description ?? ''}", read "${rows[0].description ?? ''}"`).toBe(true)
    if (expected.demo) expect(rows[0].scenarios, `${expected.name} carries no scenario`).toBe(0)
  }
})
