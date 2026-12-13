/** The reference clinical catalogue (material/reference/catalogue.md) as the seed must provision it: data the scenarios compare against. */

export type TerminologyLabel = 'GST' | 'SNOMED CT' | 'LOINC'

/** Section 1: the 51 seeded Observables, codings in attach order. */
export const SEEDED_OBSERVABLES: { name: string; codings: { system: TerminologyLabel; code: string; display: string }[] }[] = [
  { name: 'Diarrhea', codings: [{ system: 'GST', code: 'C205941', display: 'Diarrhea' }, { system: 'SNOMED CT', code: '62315008', display: 'Diarrhea' }] },
  { name: 'Nausea', codings: [{ system: 'GST', code: 'C205934', display: 'Nausea' }, { system: 'SNOMED CT', code: '422587007', display: 'Nausea' }] },
  { name: 'Vomiting', codings: [{ system: 'GST', code: 'C205935', display: 'Vomiting' }, { system: 'SNOMED CT', code: '422400008', display: 'Vomiting' }] },
  { name: 'Constipation', codings: [{ system: 'GST', code: 'C205940', display: 'Constipation' }, { system: 'SNOMED CT', code: '14760008', display: 'Constipation' }] },
  { name: 'Numbness & tingling', codings: [{ system: 'GST', code: 'C205964', display: 'Numbness & tingling' }] },
  { name: 'Hand-foot syndrome', codings: [{ system: 'GST', code: 'C205955', display: 'Hand-foot syndrome' }] },
  { name: 'Radiation skin reaction', codings: [{ system: 'GST', code: 'C205961', display: 'Radiation skin reaction' }] },
  { name: 'Depressive symptoms', codings: [] },
  { name: 'Anxious', codings: [{ system: 'GST', code: 'C205979', display: 'Anxious' }] },
  { name: 'Fatigue', codings: [{ system: 'GST', code: 'C205978', display: 'Fatigue' }, { system: 'SNOMED CT', code: '84229001', display: 'Fatigue' }] },
  { name: 'Fever', codings: [] },
  { name: 'General pain', codings: [{ system: 'GST', code: 'C205973', display: 'General pain' }, { system: 'SNOMED CT', code: '22253000', display: 'Pain' }] },
  { name: 'Absolute neutrophil count (ANC)', codings: [] },
  { name: 'Platelet count', codings: [] },
  { name: 'Hemoglobin', codings: [] },
  { name: 'Plasma uracil (DPD status)', codings: [] },
  { name: 'Body weight', codings: [{ system: 'LOINC', code: '29463-7', display: 'Body weight' }] },
  { name: 'Body temperature', codings: [{ system: 'LOINC', code: '8310-5', display: 'Body temperature' }] },
  { name: 'Other bothersome symptoms', codings: [] },
  { name: 'Global health status / quality of life (DLWQ)', codings: [] },
  { name: 'Pre-cycle blood test', codings: [] },
  { name: 'Shortness of breath', codings: [{ system: 'GST', code: 'C205944', display: 'Shortness of breath' }, { system: 'SNOMED CT', code: '267036007', display: 'Dyspnea' }] },
  { name: 'Bruising', codings: [{ system: 'GST', code: 'C205998', display: 'Bruising' }] },
  { name: 'Nosebleed', codings: [{ system: 'GST', code: 'C206003', display: 'Nosebleed' }] },
  { name: 'Chills', codings: [{ system: 'GST', code: 'C205999', display: 'Chills' }] },
  { name: 'Increased sweating', codings: [{ system: 'GST', code: 'C206000', display: 'Increased sweating' }] },
  { name: 'Coughing', codings: [{ system: 'GST', code: 'C205945', display: 'Coughing' }] },
  { name: 'Heart palpitations', codings: [{ system: 'GST', code: 'C205948', display: 'Heart palpitations' }] },
  { name: 'Headache', codings: [{ system: 'GST', code: 'C205974', display: 'Headache' }] },
  { name: 'Dizziness', codings: [{ system: 'GST', code: 'C205965', display: 'Dizziness' }] },
  { name: 'Blurred vision', codings: [{ system: 'GST', code: 'C205966', display: 'Blurred vision' }] },
  { name: 'Difficulty swallowing', codings: [{ system: 'GST', code: 'C205927', display: 'Difficulty Swallowing' }] },
  { name: 'Voice quality changes', codings: [{ system: 'GST', code: 'C205930', display: 'Voice quality changes' }] },
  { name: 'Hoarseness', codings: [{ system: 'GST', code: 'C205931', display: 'Hoarseness' }] },
  { name: 'Discouraged', codings: [{ system: 'GST', code: 'C205980', display: 'Discouraged' }] },
  { name: 'Sad', codings: [{ system: 'GST', code: 'C205981', display: 'Sad' }] },
  { name: 'Concentration', codings: [{ system: 'GST', code: 'C205971', display: 'Concentration' }] },
  { name: 'Memory', codings: [{ system: 'GST', code: 'C205972', display: 'Memory' }] },
  { name: 'Insomnia', codings: [{ system: 'GST', code: 'C205977', display: 'Insomnia' }, { system: 'SNOMED CT', code: '193462001', display: 'Insomnia' }] },
  { name: 'Decreased appetite', codings: [{ system: 'GST', code: 'C205933', display: 'Decreased appetite' }, { system: 'SNOMED CT', code: '79890006', display: 'Loss of appetite' }] },
  { name: 'Blood pressure', codings: [{ system: 'LOINC', code: '85354-9', display: 'Blood pressure panel with all children optional' }] },
  { name: 'Heart rate', codings: [{ system: 'LOINC', code: '8867-4', display: 'Heart rate' }] },
  { name: 'Oxygen saturation', codings: [{ system: 'LOINC', code: '59408-5', display: 'Oxygen saturation in Arterial blood by Pulse oximetry' }] },
  { name: 'Physical functioning (DLWQ)', codings: [] },
  { name: 'Role functioning (DLWQ)', codings: [] },
  { name: 'Emotional functioning (DLWQ)', codings: [] },
  { name: 'Social functioning (DLWQ)', codings: [] },
  { name: 'Financial difficulties (DLWQ)', codings: [] },
  { name: 'REM sleep behavior disorder', codings: [{ system: 'SNOMED CT', code: '415238003', display: 'REM sleep behavior disorder' }] },
  { name: 'Visual hallucinations', codings: [{ system: 'SNOMED CT', code: '64269007', display: 'Visual hallucinations' }] },
  { name: 'Screening instrument A (pending instrument)', codings: [] },
]

/** Section 4: the seeded Modules that have a composition, blocks in position order (sensor name, required). */
export const SEEDED_COMPOSITIONS: { module: string; blocks: { sensor: string; required: boolean }[] }[] = [
  {
    module: 'Symptom monitoring',
    blocks: [
      { sensor: 'Diarrhea · 24 hours', required: true },
      { sensor: 'Nausea · 24 hours', required: true },
      { sensor: 'Fatigue · 24 hours', required: true },
    ],
  },
  {
    module: 'Symptom questionnaire A',
    blocks: [
      { sensor: 'Fatigue · 24 hours', required: true },
      { sensor: 'Nausea · 24 hours', required: true },
      { sensor: 'Diarrhea · 24 hours', required: true },
      { sensor: 'General pain · 24 hours', required: true },
      { sensor: 'Shortness of breath · 24 hours', required: true },
      { sensor: 'Bruising · 24 hours', required: true },
      { sensor: 'Nosebleed · 24 hours', required: true },
      { sensor: 'Chills · 24 hours', required: true },
      { sensor: 'Increased sweating · 24 hours', required: true },
      { sensor: 'Coughing · 24 hours', required: true },
      { sensor: 'Heart palpitations · 24 hours', required: true },
      { sensor: 'Headache · 24 hours', required: true },
      { sensor: 'Dizziness · 24 hours', required: true },
      { sensor: 'Numbness & tingling · 24 hours', required: true },
      { sensor: 'Blurred vision · 24 hours', required: true },
      { sensor: 'Difficulty swallowing · 24 hours', required: true },
      { sensor: 'Voice quality changes · 24 hours', required: true },
      { sensor: 'Hoarseness · 24 hours', required: true },
      { sensor: 'Other symptoms · 24 hours', required: false },
    ],
  },
  {
    module: 'Symptom questionnaire B',
    blocks: [
      { sensor: 'Fatigue · 7 days', required: true },
      { sensor: 'Nausea · 7 days', required: true },
      { sensor: 'Diarrhea · 7 days', required: true },
      { sensor: 'General pain · 7 days', required: true },
      { sensor: 'Shortness of breath · 7 days', required: true },
      { sensor: 'Bruising · 7 days', required: true },
      { sensor: 'Nosebleed · 7 days', required: true },
      { sensor: 'Dizziness · 7 days', required: true },
      { sensor: 'Numbness & tingling · 7 days', required: true },
      { sensor: 'Difficulty swallowing · 7 days', required: true },
      { sensor: 'Voice quality changes · 7 days', required: true },
      { sensor: 'Hoarseness · 7 days', required: true },
      { sensor: 'Anxious · 7 days', required: true },
      { sensor: 'Discouraged · 7 days', required: true },
      { sensor: 'Sad · 7 days', required: true },
      { sensor: 'Concentration · 7 days', required: true },
      { sensor: 'Memory · 7 days', required: true },
      { sensor: 'Other symptoms · 7 days', required: false },
    ],
  },
  {
    module: 'Vital signs',
    blocks: [
      { sensor: 'Body temperature', required: true },
      { sensor: 'Blood pressure', required: false },
      { sensor: 'Heart rate', required: false },
      { sensor: 'Oxygen saturation', required: false },
      { sensor: 'Body weight', required: false },
    ],
  },
  {
    module: 'Daily Living and Wellbeing Questionnaire (30 items)',
    blocks: [
      { sensor: 'DLWQ · Q1', required: true },
      { sensor: 'DLWQ · Q2', required: true },
      { sensor: 'DLWQ · Q3', required: true },
      { sensor: 'DLWQ · Q4', required: true },
      { sensor: 'DLWQ · Q5', required: true },
      { sensor: 'DLWQ · Q6', required: true },
      { sensor: 'DLWQ · Q7', required: true },
      { sensor: 'DLWQ · Q8', required: true },
      { sensor: 'DLWQ · Q9', required: true },
      { sensor: 'DLWQ · Q10', required: true },
      { sensor: 'DLWQ · Q11', required: true },
      { sensor: 'DLWQ · Q12', required: true },
      { sensor: 'DLWQ · Q13', required: true },
      { sensor: 'DLWQ · Q14', required: true },
      { sensor: 'DLWQ · Q15', required: true },
      { sensor: 'DLWQ · Q16', required: true },
      { sensor: 'DLWQ · Q17', required: true },
      { sensor: 'DLWQ · Q18', required: true },
      { sensor: 'DLWQ · Q19', required: true },
      { sensor: 'DLWQ · Q20', required: true },
      { sensor: 'DLWQ · Q21', required: true },
      { sensor: 'DLWQ · Q22', required: true },
      { sensor: 'DLWQ · Q23', required: true },
      { sensor: 'DLWQ · Q24', required: true },
      { sensor: 'DLWQ · Q25', required: true },
      { sensor: 'DLWQ · Q26', required: true },
      { sensor: 'DLWQ · Q27', required: true },
      { sensor: 'DLWQ · Q28', required: true },
      { sensor: 'DLWQ · Q29', required: true },
      { sensor: 'DLWQ · Q30', required: true },
    ],
  },
  {
    module: 'Neurological screening',
    blocks: [
      { sensor: 'Screening instrument A (pending instrument)', required: true },
      { sensor: 'Screening instrument B (pending instrument)', required: true },
      { sensor: 'Screening instrument C (pending instrument)', required: true },
    ],
  },
]

/** Section 4: the names of the 12 seeded Modules (every one PRO). */
export const SEEDED_MODULE_NAMES = [
  'Symptom monitoring',
  'PRO questionnaires',
  'Vital signs',
  'Laboratory tests',
  'Current treatment',
  'Therapeutic patient education',
  'Appointments',
  'Messaging',
  'Symptom questionnaire A',
  'Symptom questionnaire B',
  'Daily Living and Wellbeing Questionnaire (30 items)',
  'Neurological screening',
]

/** Section 8: the 9 seeded Program Templates, with their description (null for "-"); only the last carries scenarios. */
export const SEEDED_TEMPLATES: { name: string; description: string | null; demo: boolean }[] = [
  { name: 'Chemotherapy follow-up', description: 'Patients on chemotherapy: weekly monitoring of symptoms and tolerance during the treatment.', demo: true },
  { name: 'Immunotherapy follow-up', description: 'Monitoring of immune-related adverse events throughout the immunotherapy.', demo: true },
  { name: 'Radiotherapy follow-up', description: 'Follow-up of the effects of radiotherapy during and after the sessions.', demo: true },
  { name: 'Cancer surgery · preparation and recovery', description: null, demo: true },
  { name: 'Supportive care', description: "Support for the patient's needs alongside the cancer treatment.", demo: true },
  { name: 'Post-treatment surveillance', description: null, demo: true },
  { name: 'Palliative care', description: null, demo: true },
  { name: 'Cancer rehabilitation', description: null, demo: true },
  {
    name: 'Quality of Life follow-up · ePRO follow-up',
    description: 'Electronic patient-reported follow-up over 367 days, anchored on the treatment infusion.',
    demo: false,
  },
]

/** A window of the reference program: open shift in days, closing either at the next occurrence (at most N days) or N days after the control point. */
export type ExpectedClose = { atNextAtMost: number } | { offset: number }

/** The requests of one control point: its modules in order, sharing one window opening at 10:00 with no closing time of day. */
export interface ExpectedRequests {
  modules: string[]
  open: number
  close: ExpectedClose
}

export type ExpectedStep =
  | { kind: 'explicit'; label: null; controlPoints: ({ offset: number; occurrenceName: string | null } & ExpectedRequests)[] }
  | { kind: 'periodic'; label: string | null; every: number; lasts: number; occurrenceName: string } & ExpectedRequests

/** Section 8.2: the Quality of Life follow-up program, field by field (shifts in calendar days). */
export const QOL_FOLLOWUP: {
  name: string
  timeZone: string
  scenarios: { name: string; anchor: { eventType: string; subType: string }; steps: ExpectedStep[] }[]
} = {
  name: 'Quality of Life follow-up · ePRO follow-up',
  timeZone: 'America/Los_Angeles',
  scenarios: [
    {
      name: 'Baseline before lymphodepletion',
      anchor: { eventType: 'cure', subType: 'lymphodepletion' },
      steps: [
        {
          kind: 'explicit',
          label: null,
          controlPoints: [
            { offset: -3, occurrenceName: 'Baseline assessment set', modules: ['Symptom questionnaire A', 'Vital signs'], open: -2, close: { atNextAtMost: 14 } },
          ],
        },
      ],
    },
    {
      name: 'Symptom follow-up after the treatment infusion',
      anchor: { eventType: 'cure', subType: 'treatment-infusion' },
      steps: [
        { kind: 'periodic', label: 'Early follow-up (questionnaire A)', every: 1, lasts: 36, occurrenceName: 'Daily Symptom A', modules: ['Symptom questionnaire A'], open: 0, close: { atNextAtMost: 1 } },
        { kind: 'periodic', label: 'Late follow-up (questionnaire B)', every: 7, lasts: 54, occurrenceName: 'Weekly Symptom B', modules: ['Symptom questionnaire B'], open: 0, close: { atNextAtMost: 6 } },
      ],
    },
    {
      name: 'Weekly vital signs, Day 0 to Day 35',
      anchor: { eventType: 'cure', subType: 'treatment-infusion' },
      steps: [{ kind: 'periodic', label: null, every: 7, lasts: 36, occurrenceName: 'Weekly vital signs', modules: ['Vital signs'], open: 0, close: { atNextAtMost: 6 } }],
    },
    {
      name: 'Quality of life and neurological screening milestones',
      anchor: { eventType: 'cure', subType: 'treatment-infusion' },
      steps: [
        {
          kind: 'explicit',
          label: null,
          controlPoints: [
            { offset: -8, occurrenceName: null, modules: ['Daily Living and Wellbeing Questionnaire (30 items)', 'Neurological screening'], open: -2, close: { atNextAtMost: 42 } },
            { offset: 35, occurrenceName: 'Day +35 assessment set', modules: ['Daily Living and Wellbeing Questionnaire (30 items)', 'Neurological screening'], open: 0, close: { atNextAtMost: 54 } },
            { offset: 90, occurrenceName: 'Month 3', modules: ['Symptom questionnaire B', 'Daily Living and Wellbeing Questionnaire (30 items)', 'Neurological screening'], open: 0, close: { atNextAtMost: 89 } },
            { offset: 180, occurrenceName: 'Month 6', modules: ['Symptom questionnaire B', 'Daily Living and Wellbeing Questionnaire (30 items)', 'Neurological screening'], open: 0, close: { atNextAtMost: 89 } },
            { offset: 270, occurrenceName: 'Month 9', modules: ['Symptom questionnaire B', 'Daily Living and Wellbeing Questionnaire (30 items)', 'Neurological screening'], open: 0, close: { atNextAtMost: 89 } },
            { offset: 360, occurrenceName: 'Month 12', modules: ['Symptom questionnaire B', 'Daily Living and Wellbeing Questionnaire (30 items)', 'Neurological screening'], open: 0, close: { offset: 7 } },
          ],
        },
      ],
    },
  ],
}

/** Sections 3.2 and 7: the 62 graded questions (frequency, severity, interference) of Symptom questionnaire A and B, each carrying `graded-appearance`. */
export const GRADED_QUESTIONS: { sensor: string; question: string }[] = [
  { sensor: 'Fatigue · 24 hours', question: 'severity' },
  { sensor: 'Fatigue · 24 hours', question: 'interference' },
  { sensor: 'Nausea · 24 hours', question: 'frequency' },
  { sensor: 'Nausea · 24 hours', question: 'severity' },
  { sensor: 'Diarrhea · 24 hours', question: 'frequency' },
  { sensor: 'General pain · 24 hours', question: 'frequency' },
  { sensor: 'General pain · 24 hours', question: 'severity' },
  { sensor: 'General pain · 24 hours', question: 'interference' },
  { sensor: 'Shortness of breath · 24 hours', question: 'severity' },
  { sensor: 'Shortness of breath · 24 hours', question: 'interference' },
  { sensor: 'Nosebleed · 24 hours', question: 'frequency' },
  { sensor: 'Nosebleed · 24 hours', question: 'severity' },
  { sensor: 'Chills · 24 hours', question: 'frequency' },
  { sensor: 'Chills · 24 hours', question: 'severity' },
  { sensor: 'Increased sweating · 24 hours', question: 'frequency' },
  { sensor: 'Increased sweating · 24 hours', question: 'severity' },
  { sensor: 'Coughing · 24 hours', question: 'severity' },
  { sensor: 'Coughing · 24 hours', question: 'interference' },
  { sensor: 'Heart palpitations · 24 hours', question: 'frequency' },
  { sensor: 'Heart palpitations · 24 hours', question: 'severity' },
  { sensor: 'Headache · 24 hours', question: 'frequency' },
  { sensor: 'Headache · 24 hours', question: 'severity' },
  { sensor: 'Headache · 24 hours', question: 'interference' },
  { sensor: 'Dizziness · 24 hours', question: 'severity' },
  { sensor: 'Dizziness · 24 hours', question: 'interference' },
  { sensor: 'Numbness & tingling · 24 hours', question: 'severity' },
  { sensor: 'Numbness & tingling · 24 hours', question: 'interference' },
  { sensor: 'Blurred vision · 24 hours', question: 'severity' },
  { sensor: 'Blurred vision · 24 hours', question: 'interference' },
  { sensor: 'Difficulty swallowing · 24 hours', question: 'severity' },
  { sensor: 'Hoarseness · 24 hours', question: 'severity' },
  { sensor: 'Fatigue · 7 days', question: 'severity' },
  { sensor: 'Fatigue · 7 days', question: 'interference' },
  { sensor: 'Nausea · 7 days', question: 'frequency' },
  { sensor: 'Nausea · 7 days', question: 'severity' },
  { sensor: 'Diarrhea · 7 days', question: 'frequency' },
  { sensor: 'General pain · 7 days', question: 'frequency' },
  { sensor: 'General pain · 7 days', question: 'severity' },
  { sensor: 'General pain · 7 days', question: 'interference' },
  { sensor: 'Shortness of breath · 7 days', question: 'severity' },
  { sensor: 'Shortness of breath · 7 days', question: 'interference' },
  { sensor: 'Nosebleed · 7 days', question: 'frequency' },
  { sensor: 'Nosebleed · 7 days', question: 'severity' },
  { sensor: 'Dizziness · 7 days', question: 'severity' },
  { sensor: 'Dizziness · 7 days', question: 'interference' },
  { sensor: 'Numbness & tingling · 7 days', question: 'severity' },
  { sensor: 'Numbness & tingling · 7 days', question: 'interference' },
  { sensor: 'Difficulty swallowing · 7 days', question: 'severity' },
  { sensor: 'Hoarseness · 7 days', question: 'severity' },
  { sensor: 'Anxious · 7 days', question: 'frequency' },
  { sensor: 'Anxious · 7 days', question: 'severity' },
  { sensor: 'Anxious · 7 days', question: 'interference' },
  { sensor: 'Discouraged · 7 days', question: 'frequency' },
  { sensor: 'Discouraged · 7 days', question: 'severity' },
  { sensor: 'Discouraged · 7 days', question: 'interference' },
  { sensor: 'Sad · 7 days', question: 'frequency' },
  { sensor: 'Sad · 7 days', question: 'severity' },
  { sensor: 'Sad · 7 days', question: 'interference' },
  { sensor: 'Concentration · 7 days', question: 'severity' },
  { sensor: 'Concentration · 7 days', question: 'interference' },
  { sensor: 'Memory · 7 days', question: 'severity' },
  { sensor: 'Memory · 7 days', question: 'interference' },
]

/** Sections 3.2 and 7: the 4 presence questions of Symptom questionnaire A and B, carrying no signal rule. */
export const PRESENCE_QUESTIONS: { sensor: string; question: string }[] = [
  { sensor: 'Bruising · 24 hours', question: 'presence' },
  { sensor: 'Voice quality changes · 24 hours', question: 'presence' },
  { sensor: 'Bruising · 7 days', question: 'presence' },
  { sensor: 'Voice quality changes · 7 days', question: 'presence' },
]

/** Sections 3.2 and 7: the 2 "Other symptoms" free text questions, carrying `free-text-reported`. */
export const OTHER_SYMPTOMS_QUESTIONS: { sensor: string; question: string }[] = [
  { sensor: 'Other symptoms · 24 hours', question: 'other-symptoms' },
  { sensor: 'Other symptoms · 7 days', question: 'other-symptoms' },
]
