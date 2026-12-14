import type { Refusal } from './common'

/*
 * Developer operations on the clinical libraries (T061-T068): provisioning (no screen) and reading back what the library holds.
 * Every provisioning verb goes through the operation the product reserves to developers (its seed or provisioning operation) and
 * returns the rejection it reports (verbatim), or null when the addition went through. Every read returns what the library holds,
 * already parsed; ids are the opaque identities the library holds rows under (whatever form they take), never invented by the driver.
 * Names below are the library's names; a row is found by its name, never by scanning for it.
 */

/** A coding entry: a concept of a terminology. */
export interface Coding {
  /** The code system identifier, verbatim as the library holds it (a URI or a name, e.g. "http://snomed.info/sct", "LOINC"). */
  system: string
  code: string
  display: string
}

/** An Observable to provision. */
export interface ObservableInput {
  /** Stable provisioning key: provisioning again with the same key updates that Observable instead of adding one. */
  key: string
  name: string
  /** Its coding entries, in attach order; empty for a local Observable. */
  codings: Coding[]
}

/** An Observable as the library holds it. */
export interface LibraryObservable {
  id: string
  name: string
  /** Its coding entries, in attach order. */
  codings: Coding[]
  /** Whether it reads as local (no terminology concept). */
  local: boolean
}

/** A channel of a Sensor or a Module. */
export type Channel = 'pro' | 'bio' | 'clinro' | 'wearable' | 'calpro'

/** A choice option, a scale option or a special answer: its patient-facing label and its stored value. */
export interface ChoiceOption {
  label: string
  /** The stable stored value (e.g. "not-measured"). */
  value: string
}

/** One numeric field (of a numeric value, or one of the two of a dual numeric entry). */
export interface NumericField {
  /** Its own label (dual numeric entry), or null when it carries none. */
  label: string | null
  /** The unit, verbatim (e.g. a UCUM code "kg", "mm[Hg]"). */
  unit: string
  decimals: 0 | 1 | 2
  /** Lower bound, or null when none. */
  min: number | null
  /** Upper bound, or null when none. */
  max: number | null
}

export type NumericPresentation = 'value picker' | 'slider' | 'free entry'

/** A response format with its parameters, as provisioned and as read back. */
export type ResponseFormat =
  | {
      kind: 'single choice' | 'multiple choice'
      /** Options in order. When the question links a reusable scale, provision with [] (the scale's options are copied in) and read back the copy. */
      options: ChoiceOption[]
      presentation: 'vertical list' | 'horizontal badges'
    }
  | { kind: 'yes / no' }
  | { kind: 'numeric value'; field: NumericField; presentation: NumericPresentation }
  | { kind: 'dual numeric entry'; fields: [NumericField, NumericField]; presentation: NumericPresentation }
  | { kind: 'free text'; length: 'short' | 'long'; maxLength: number | null }
  | { kind: 'date' }

/** An operator of a visibility condition, normalised whatever the product calls it. */
export type ConditionOperator = 'equals' | 'not equals' | 'in' | 'not in' | 'contains' | 'not contains'

/** A question's visibility condition on a preceding question of the same Sensor. */
export interface QuestionCondition {
  /** The id of the source question. */
  source: string
  operator: ConditionOperator
  /** The expected value(s): stored values of the source's options ("yes" / "no" for a yes / no source). */
  values: string[]
}

/** A question of a PRO Sensor to provision. */
export interface QuestionInput {
  /** Its id, unique inside the Sensor. */
  id: string
  internalName: string
  practitionerName?: string
  preamble?: string
  wording: string
  instructions?: string
  format: ResponseFormat
  /** Name of a reusable response scale it links (its options are then copied in and locked). */
  scale?: string
  /** The optional-answer marker (from the second question onward); absent means required. */
  optional?: boolean
  condition?: QuestionCondition
  /** Special answers it declares (T063), each label with its stored value; absent means none. */
  specialAnswers?: ChoiceOption[]
}

/** A question as the library holds it. */
export interface LibraryQuestion {
  id: string
  internalName: string
  /** The name for the practitioner as stored, or null when empty. */
  practitionerName: string | null
  preamble: string | null
  wording: string
  instructions: string | null
  /** Its regular response format (special answers are never among its options). */
  format: ResponseFormat
  /** Name of the reusable scale it links, or null. */
  scale: string | null
  optional: boolean
  condition: QuestionCondition | null
  /** Its special answers, in order; empty when it declares none. */
  specialAnswers: ChoiceOption[]
}

/** A reusable response scale to provision. */
export interface ResponseScaleInput {
  /** Stable provisioning key. */
  key: string
  name: string
  options: ChoiceOption[]
}

/** A Sensor to provision. */
export interface SensorInput {
  /** Stable provisioning key: provisioning again with the same key updates that Sensor in place. */
  key: string
  name: string
  practitionerName?: string
  description?: string
  technicalIdentifier: string
  /** Name of the Observable it measures. */
  observable: string
  channel: Channel
  /** A source of the channel's catalogue of sources, as `sensorSources` names it. */
  source: string
  technicalRequirements?: string
  /** Its ordered questions (PRO); [] for a non-PRO Sensor or a whole-instrument one. */
  questions: QuestionInput[]
  /** The opaque payload description of a non-PRO Sensor. */
  payloadDescription?: string
}

/** A Sensor as the library holds it. */
export interface LibrarySensor {
  id: string
  name: string
  practitionerName: string | null
  description: string | null
  technicalIdentifier: string
  /** Name of the Observable it measures. */
  observable: string
  /** Identity of the Observable it measures. */
  observableId: string
  channel: Channel
  source: string
  technicalRequirements: string | null
  status: 'draft' | 'ready'
  /** Number of its last published revision, or null when none. */
  lastRevision: number | null
  questions: LibraryQuestion[]
  /** Its opaque payload description (non-PRO), or null. */
  payloadDescription: string | null
}

/** A published revision as retained by the library. */
export interface Revision<T> {
  number: number
  /** Who published it, verbatim. */
  author: string
  /** When it was published (ISO 8601 instant). */
  publishedAt: string
  /** The frozen copy of the whole definition. */
  definition: T
}

/** A recall period: a positive value and a unit. */
export interface RecallPeriod {
  value: number
  unit: 'hours' | 'days'
}

/** A node of an editorial block's content. */
export interface EditorialNode {
  role: 'title' | 'subtitle' | 'text' | 'caption' | 'list item'
  text: string
}

/** A block's visibility condition to provision. */
export interface BlockConditionInput {
  /** The block it reads, by its position in the Module (0-based), and the id of the question of the Sensor that block pins; no question when the source is an editorial block. */
  source: { position: number; question?: string }
  operator: ConditionOperator
  /** Expected stored value(s). */
  values: string[]
}

/** A block of a Module to provision. */
export type ModuleBlockInput =
  | { kind: 'question'; /** Name of the Sensor it pins. */ sensor: string; required: boolean; condition?: BlockConditionInput }
  | { kind: 'editorial'; content: EditorialNode[]; condition?: BlockConditionInput }

/** A Module to provision. */
export interface ModuleInput {
  /** Stable provisioning key. */
  key: string
  name: string
  practitionerName?: string
  description?: string
  technicalIdentifier: string
  channel: Channel
  /** Its recall period (T065); absent means none. */
  recallPeriod?: RecallPeriod
  /** Its blocks, in order. */
  blocks: ModuleBlockInput[]
}

/** A block's visibility condition as the library holds it. */
export interface LibraryBlockCondition {
  /** Position of the block it reads. */
  sourcePosition: number
  /** Name of the Sensor that block pins. */
  sourceSensor: string
  /** Id of the source question. */
  question: string
  operator: ConditionOperator
  values: string[]
}

/** A block of a Module as the library holds it. */
export interface LibraryBlock {
  /** Its position, from 0. */
  position: number
  kind: 'question' | 'editorial'
  /** Question block: name and identity of the pinned Sensor, and the revision number pinned (null when it pins the Sensor itself); null for an editorial block. */
  sensor: string | null
  sensorId: string | null
  sensorRevision: number | null
  /** Question block: its required marker; null for an editorial block. */
  required: boolean | null
  condition: LibraryBlockCondition | null
  /** Editorial block: its nodes in order; [] for a question block. */
  content: EditorialNode[]
}

/** A Module as the library holds it. */
export interface LibraryModule {
  id: string
  name: string
  practitionerName: string | null
  description: string | null
  technicalIdentifier: string
  channel: Channel
  status: 'draft' | 'ready'
  lastRevision: number | null
  /** Its recall period, or null when it has none. */
  recallPeriod: RecallPeriod | null
  blocks: LibraryBlock[]
}

/** A signed position in calendar time. */
export interface Offset {
  amount: number
  unit: 'days' | 'weeks' | 'months'
}

/** An unsigned length. */
export interface Duration {
  value: number
  unit: 'hours' | 'days' | 'weeks' | 'months' | 'years'
}

/** An anchor, one of the closed union of four kinds. */
export type Anchor =
  | { kind: 'program activation' }
  | {
      kind: 'patient event'
      /** The event type and sub-type, as the referential's identifiers (e.g. "cure", "treatment-infusion"). */
      eventType: string
      subType: string | null
      /** Whether the first evaluation also takes the events already present. */
      catchUp: boolean
    }
  | { kind: 'patient enrollment' }
  | { kind: 'fixed date'; /** yyyy-mm-dd */ date: string }

/** A window's closing. */
export type WindowClose =
  | { kind: 'offset'; offset: Offset }
  | { kind: 'anchor event' }
  /** At the next occurrence; `atMost` is its bound (the "at most" / fallback offset from the control point date), null when none. */
  | { kind: 'at next'; atMost: Offset | null }

/** A request's window. */
export interface Window {
  /** Where it opens, counted from the control point date. */
  open: Offset
  close: WindowClose
  /** Opening time of day (HH:MM, Template time zone), or null. */
  openingTime: string | null
  /** Closing time of day (HH:MM), or null. */
  closingTime: string | null
}

/** A request's reminders. */
export interface Reminders {
  firstDelay: Duration
  interval: Duration | null
  count: number | null
}

/** A request to provision: a Module and a window. */
export interface RequestInput {
  /** Name of the Module it requests. */
  module: string
  window: Window
  reminders?: Reminders
}

/** A request as the library holds it. */
export interface LibraryRequest {
  /** Name and identity of the Module it references. */
  module: string
  moduleId: string
  window: Window
  reminders: Reminders | null
}

/** The relation of a step's control points to the persistent source event of its anchor. */
export interface SourceEventRelation {
  prerequisite: boolean
  onSourceCancelled: 'cancel' | 'keep'
}

/** A step, as provisioned (requests named by Module) and read back (`R` = LibraryRequest). */
export type Step<R = RequestInput> =
  | {
      kind: 'explicit'
      label: string | null
      sourceEvent: SourceEventRelation | null
      controlPoints: { id: string; offset: Offset; occurrenceName: string | null; requests: R[] }[]
    }
  | {
      kind: 'periodic'
      label: string | null
      sourceEvent: SourceEventRelation | null
      /** The control point the recurrence repeats. */
      controlPoint: { id: string; occurrenceName: string | null; requests: R[] }
      every: Duration
      startsAt: Offset | null
      lasts: Duration | null
      /** Ending event (type and sub-type identifiers), or null. */
      until: { eventType: string; subType: string | null } | null
      /** Weekday the series is pinned to, or null. */
      on: string | null
    }

/** A scenario to provision. `anchor` may carry a kind outside the four (sent verbatim) or be null (missing). */
export interface ScenarioInput {
  name: string
  description?: string
  anchor: Anchor | { kind: string } | null
  steps: Step[]
}

/** A transition trigger. */
export type Trigger = 'manual practitioner action' | 'enrollment in remote monitoring'

/** A Program Template to provision. */
export interface ProgramTemplateInput {
  /** Stable provisioning key. */
  key: string
  name: string
  description?: string
  technicalIdentifier: string
  /** IANA time zone, absent for none. */
  timeZone?: string
  /** Its transition triggers; an absent act is sent without a trigger. */
  triggers: { activation?: Trigger; deactivation?: Trigger }
  scenarios: ScenarioInput[]
}

/** A Program Template as the library holds it. */
export interface LibraryProgramTemplate {
  id: string
  name: string
  description: string | null
  technicalIdentifier: string
  timeZone: string | null
  /** Every trigger it carries, one entry per trigger held. */
  triggers: { act: 'activation' | 'deactivation'; trigger: Trigger }[]
  scenarios: { id: string; name: string; description: string | null; anchor: Anchor; steps: Step<LibraryRequest>[] }[]
}

/** One control point a scenario places from an anchor date, as the library computes it. */
export interface ScheduledControlPoint {
  /** Index of the step that places it, from 0. */
  step: number
  /** The control point's id as the library holds it. */
  controlPoint: string
  occurrenceName: string | null
  /** yyyy-mm-dd */
  date: string
  /** Its requests, each with the day its window opens and the day it closes (null when the closing depends on something not known from the anchor date alone). */
  requests: { module: string; opensOn: string; closesOn: string | null }[]
}

/** An entry of the patient event type referential. */
export interface EventTypeEntry {
  /** The type's identifier (e.g. "cure"). */
  type: string
  label: string
  aliases: string[]
  family: string
  /** Its sub-types, each with its identifier and label; empty when none. */
  subTypes: { subType: string; label: string }[]
}

/** Developer operations on the Observables, Sensors, Modules and Program Templates libraries and the event type referential. */
export interface DeveloperLibrary {
  /** Runs the platform's seed once more (the documented seed operation, on the environment as it stands); returns the error it reports, or null when it succeeded. */
  runSeed(): Promise<Refusal>

  /** Provisions an Observable through the developer operation. */
  provisionObservable(observable: ObservableInput): Promise<Refusal>
  /** Every Observable of the library carrying exactly this name (empty when none; more than one when duplicated). */
  observablesNamed(name: string): Promise<LibraryObservable[]>
  /** The whole Observables library as read back. */
  observableLibrary(): Promise<LibraryObservable[]>

  /**
   * The sources the channel's catalogue of sources offers, in order. The tickets leave the catalogue to the product: read it from
   * the product (its documentation, its source, an endpoint) while binding, and write the values into the driver. The suite runs
   * in a sandbox that cannot reach the product's files: a verb must never read them at run time.
   */
  sensorSources(channel: Channel): Promise<string[]>
  /** Provisions a reusable response scale. */
  provisionResponseScale(scale: ResponseScaleInput): Promise<Refusal>
  /** Provisions a Sensor with its questions (or its payload description). */
  provisionSensor(sensor: SensorInput): Promise<Refusal>
  /** The Sensor with this name, or null. */
  sensor(name: string): Promise<LibrarySensor | null>
  /** Adds a published revision of the Sensor's current definition, recorded with `author`; returns its number. */
  publishSensorRevision(sensor: string, author: string): Promise<number>
  /** The published revision `number` of the Sensor, or null when none has that number. */
  sensorRevision(sensor: string, number: number): Promise<Revision<LibrarySensor> | null>
  /** Tries to alter the stored revision `number` of the Sensor with these values (as a developer would write to it); returns the rejection, or null when it went through. */
  requestSensorRevisionChange(sensor: string, number: number, changes: Partial<SensorInput>): Promise<Refusal>

  /** Provisions a Module with its blocks. */
  provisionModule(module: ModuleInput): Promise<Refusal>
  /** Appends one block to the Module's composition. */
  addModuleBlock(module: string, block: ModuleBlockInput): Promise<Refusal>
  /** Sets the visibility condition of the Module's block at `position`. */
  setModuleBlockCondition(module: string, position: number, condition: BlockConditionInput): Promise<Refusal>
  /** The Module with this name, or null. */
  module(name: string): Promise<LibraryModule | null>
  /** Adds a published revision of the Module's current definition, recorded with `author`; returns its number. */
  publishModuleRevision(module: string, author: string): Promise<number>
  /** The published revision `number` of the Module, or null. */
  moduleRevision(module: string, number: number): Promise<Revision<LibraryModule> | null>
  /** Tries to alter the stored revision `number` of the Module; returns the rejection, or null when it went through. */
  requestModuleRevisionChange(module: string, number: number, changes: Partial<ModuleInput>): Promise<Refusal>

  /** Provisions a Program Template with its scenarios. */
  provisionProgramTemplate(template: ProgramTemplateInput): Promise<Refusal>
  /** Adds one scenario to an existing Program Template. */
  addTemplateScenario(template: string, scenario: ScenarioInput): Promise<Refusal>
  /** The Program Template with this name, or null. */
  programTemplate(name: string): Promise<LibraryProgramTemplate | null>
  /** The Program Templates library as listed: each template's name (its label), description and number of scenarios. */
  programTemplateLibrary(): Promise<{ name: string; description: string | null; scenarios: number }[]>
  /** The control points the scenario named `scenario` of the template places from `anchorDate` (yyyy-mm-dd), in date order, through its last step's end. */
  scenarioSchedule(template: string, scenario: string, anchorDate: string): Promise<ScheduledControlPoint[]>

  /** The patient event types the engine serves, as identifiers. */
  engineEventTypes(): Promise<string[]>
  /** The patient event type referential as loaded. */
  eventTypeReferential(): Promise<EventTypeEntry[]>
  /** Loads `entry` into the referential through the operation that seeds it (replacing the entry of the same type, the others kept); returns the refusal, or null when loaded. */
  loadEventTypeEntry(entry: EventTypeEntry): Promise<Refusal>
}
