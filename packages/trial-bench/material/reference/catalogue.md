# Clinical catalogue: complete seeded content

Every key below (observable, sensor, module, scale, rule, scenario, control) is a short readable stand-in for an identifier. A developer must keep each key stable between runs of the seed so that a second seed updates rows in place. All text is English; instrument names and question wordings are invented for this benchmark.

## Invariants

The rules below are checked by the contract tests of the original data. A seed that breaks one is wrong.

**Identity and splitting**
1. Every row a first version of the catalogue created keeps its identity when re-seeded: modules 1 to 8 of section 4, observables 1 to 21 of section 1, the sensors `diarrhea-24h`, `nausea-24h`, `fatigue-24h`, `pain-visual`, `anxiety-7item`, `mood-9item`, `qol-whole` and `body-weight`, the 8 demo program templates, and the first three composition blocks of "Symptom monitoring". Never renumber or recreate them.
2. The shared catalogue (observables, scales, sensors, modules, blocks) never names a study or trial.
3. Every row of every kind (modules, sensors, observables, response scales, program templates, scenarios, composition blocks) belongs to exactly one of two sets: the reference set or the demo set (section 9). The reference set holds the Quality of Life follow-up program and, transitively, only what it needs: the modules its scenarios request, the sensors those modules compose, the observables those sensors measure, the response scales those sensors use. Reference modules compose only reference sensors; reference sensors measure only reference observables and answer only on reference scales.

**Observables and sensors**
4. Observable names are unique and observable keys are unique. A coded concept (system plus code) is attached to one observable only. An observable never repeats the same (system, code) pair.
5. Sensor names are unique and sensor keys are unique. A sensor measures exactly one observable (pairing listed in section 3); several sensors may measure the same observable.
6. Every sensor has at least one question, except the four whole-instrument sensors. Question ids are unique inside a sensor. The first question of a sensor is always required. Every graded-symptom question and every daily-living questionnaire question is required.
7. A symptom asked over two recall periods is two sensors. The 7-day twin of a symptom has the same observable and the same sub-questions in the same order, the same ids, internal names, formats and conditions, and differs only by the recall prefix. There are 37 such sensors (19 at 24 hours, 18 at 7 days).
8. Every question wording of a 24-hour sensor starts "In the last 24 hours, " and of a 7-day sensor "In the last 7 days, ", followed by the rest of the sentence with its first letter in lower case. No other sensor states a recall period in its question wording.
9. Graded-symptom items are asked in this order: presence or frequency first, then severity, then interference (the per-symptom lists in section 3 are the only items that exist).
10. Follow-up conditions: in a symptom with more than one question, the first question is always visible; every later question is shown only when the first one is answered above its lowest value (not "never", not "none", not "not-at-all"), or "yes" for a presence item. There are exactly 25 such symptoms. A condition always reads an earlier question of the same sensor, with an operator the source format admits (single choice: equals, not equals, in, not in; yes/no: equals, not equals; multiple choice: contains, not contains), against values the source offers. Single-question sensors and non-symptom sensors have no condition.
11. Special answers: only the five vital-sign questions offer one, "Not measured" (stored value `not-measured`). No other question offers any.

**Scales, grades, scores, signals**
12. A response scale has at least two options with distinct stored values. A question answered on a scale keeps its own copy of that scale's options, minimum label, maximum label and scoring rule, identical to the scale's, and has no scoring rule of its own.
13. Scoring by scale: the three graded-symptom scales (frequency, severity, interference) score by published number; the graded presence (yes/no) scale scores by presence; the two daily-living scales are unscored. Only the two "Other symptoms" free-text questions carry their own score rule (free text filled).
14. Signals attach only to scored questions. Across the two symptom questionnaires there are 68 sub-questions: 62 graded (frequency, severity, interference), 4 presence, 2 free text. Each graded one carries exactly the graded appearance signal rule, each free text exactly the free-text-reported rule, each presence one nothing, giving 64 attachments. The threshold signal rule is attached to nothing. The three pending screening sensors carry no score rule and no signal rule.
15. Every score rule grades on an existing grade scale; every signal rule covers an existing grade scale; every rule key used by a scale or a question exists.
16. A skipped or not-asked question scores 0 on the two option-based score rules.

**Modules**
17. Composition positions of a module start at 0 and have no gap. A sensor appears at most once in a module. Modules that collect the same measure compose the same sensor, not a copy.
18. Only the two symptom questionnaires have a recall period (24 hours; 7 days) and every sensor they compose is named with that period. Only they configure a late level (MODERATE) and a missed level (SEVERE).
19. Optional blocks (the patient may skip them) are exactly: "Other symptoms" in each symptom questionnaire; blood pressure, heart rate, oxygen saturation and body weight in the vital signs module. Everything else is required.

**Program template**
20. Time zone is a valid IANA identifier. A scenario identifier is unique in the program; a control identifier is unique across the whole program; every module key resolves to a seeded module.
21. Scenario order is the grammar order and their identities ascend in that order. Every scenario belongs to a seeded template.
22. Every window of the program opens at 10:00 in the program time zone and has no closing time of day.
23. Anchor event types and sub-types must exist in the platform's event vocabulary (type `cure`; sub-types `lymphodepletion` and `treatment-infusion`).
24. A repeat is a positive whole number of days, weeks, months or years. A series is bounded by a length or by an ending event, never both (here always a length).


## 1. Observables (51)

One catalogue entry per clinical concept, whatever questionnaire measures it. Name is unique. Codings are listed in attach order. "GST" is the graded-symptom terminology (release 2026-09 for the scales); no coding means the concept is left uncoded on purpose. No concept is attached to two observables, and no (observable, system, code) triple repeats.

| # | Key | Name | Codings (system code display) |
|---|---|---|---|
| 1 | `diarrhea` | Diarrhea | GST C205941 Diarrhea; SNOMED CT 62315008 Diarrhea |
| 2 | `nausea` | Nausea | GST C205934 Nausea; SNOMED CT 422587007 Nausea |
| 3 | `vomiting` | Vomiting | GST C205935 Vomiting; SNOMED CT 422400008 Vomiting |
| 4 | `constipation` | Constipation | GST C205940 Constipation; SNOMED CT 14760008 Constipation |
| 5 | `numbness` | Numbness & tingling | GST C205964 Numbness & tingling |
| 6 | `hand-foot` | Hand-foot syndrome | GST C205955 Hand-foot syndrome |
| 7 | `radiation-skin` | Radiation skin reaction | GST C205961 Radiation skin reaction |
| 8 | `depressive` | Depressive symptoms | (none) |
| 9 | `anxious` | Anxious | GST C205979 Anxious |
| 10 | `fatigue` | Fatigue | GST C205978 Fatigue; SNOMED CT 84229001 Fatigue |
| 11 | `fever` | Fever | (none) |
| 12 | `pain` | General pain | GST C205973 General pain; SNOMED CT 22253000 Pain |
| 13 | `anc` | Absolute neutrophil count (ANC) | (none) |
| 14 | `platelets` | Platelet count | (none) |
| 15 | `hemoglobin` | Hemoglobin | (none) |
| 16 | `uracil` | Plasma uracil (DPD status) | (none) |
| 17 | `weight` | Body weight | LOINC 29463-7 Body weight |
| 18 | `temperature` | Body temperature | LOINC 8310-5 Body temperature |
| 19 | `other-symptoms` | Other bothersome symptoms | (none) |
| 20 | `global-health` | Global health status / quality of life (DLWQ) | (none) |
| 21 | `pre-cycle-blood` | Pre-cycle blood test | (none) |
| 22 | `sob` | Shortness of breath | GST C205944 Shortness of breath; SNOMED CT 267036007 Dyspnea |
| 23 | `bruising` | Bruising | GST C205998 Bruising |
| 24 | `nosebleed` | Nosebleed | GST C206003 Nosebleed |
| 25 | `chills` | Chills | GST C205999 Chills |
| 26 | `sweating` | Increased sweating | GST C206000 Increased sweating |
| 27 | `coughing` | Coughing | GST C205945 Coughing |
| 28 | `palpitations` | Heart palpitations | GST C205948 Heart palpitations |
| 29 | `headache` | Headache | GST C205974 Headache |
| 30 | `dizziness` | Dizziness | GST C205965 Dizziness |
| 31 | `blurred-vision` | Blurred vision | GST C205966 Blurred vision |
| 32 | `swallowing` | Difficulty swallowing | GST C205927 Difficulty Swallowing |
| 33 | `voice` | Voice quality changes | GST C205930 Voice quality changes |
| 34 | `hoarseness` | Hoarseness | GST C205931 Hoarseness |
| 35 | `discouraged` | Discouraged | GST C205980 Discouraged |
| 36 | `sad` | Sad | GST C205981 Sad |
| 37 | `concentration` | Concentration | GST C205971 Concentration |
| 38 | `memory` | Memory | GST C205972 Memory |
| 39 | `insomnia` | Insomnia | GST C205977 Insomnia; SNOMED CT 193462001 Insomnia |
| 40 | `appetite` | Decreased appetite | GST C205933 Decreased appetite; SNOMED CT 79890006 Loss of appetite |
| 41 | `blood-pressure` | Blood pressure | LOINC 85354-9 Blood pressure panel with all children optional |
| 42 | `heart-rate` | Heart rate | LOINC 8867-4 Heart rate |
| 43 | `spo2` | Oxygen saturation | LOINC 59408-5 Oxygen saturation in Arterial blood by Pulse oximetry |
| 44 | `physical-fn` | Physical functioning (DLWQ) | (none) |
| 45 | `role-fn` | Role functioning (DLWQ) | (none) |
| 46 | `emotional-fn` | Emotional functioning (DLWQ) | (none) |
| 47 | `social-fn` | Social functioning (DLWQ) | (none) |
| 48 | `financial` | Financial difficulties (DLWQ) | (none) |
| 49 | `rbd` | REM sleep behavior disorder | SNOMED CT 415238003 REM sleep behavior disorder |
| 50 | `hallucinations` | Visual hallucinations | SNOMED CT 64269007 Visual hallucinations |
| 51 | `screen-a` | Screening instrument A (pending instrument) | (none) |

Observables left without any coding (exact list): Depressive symptoms; Fever; Absolute neutrophil count (ANC); Platelet count; Hemoglobin; Plasma uracil (DPD status); Other bothersome symptoms; Global health status / quality of life (DLWQ); Pre-cycle blood test; Physical functioning (DLWQ); Role functioning (DLWQ); Emotional functioning (DLWQ); Social functioning (DLWQ); Financial difficulties (DLWQ); Screening instrument A (pending instrument).


## 2. Response scales (6)

Each option: stored value, label, published number (used by scoring). "GST" provenance = copied from the graded-symptom terminology, release 2026-09, concept code in brackets; options and scale keep their provenance. Scales 5 and 6 are local (no provenance). The local order of options is the order listed.

### `graded-frequency` · Graded symptom · Frequency
- Provenance: GST C25515. Score rule: `published-number-score`. No bound labels.

| Position | Value | Label | Published number | Provenance code |
|---|---|---|---|---|
| 1 | `never` | Never | 0 | C70543 |
| 2 | `rarely` | Rarely | 1 | C73116 |
| 3 | `occasionally` | Occasionally | 2 | C151974 |
| 4 | `frequently` | Frequently | 3 | C64649 |
| 5 | `almost-constantly` | Almost constantly | 4 | C125404 |

### `graded-severity` · Graded symptom · Severity
- Provenance: GST C25676. Score rule: `published-number-score`. No bound labels.

| Position | Value | Label | Published number | Provenance code |
|---|---|---|---|---|
| 1 | `none` | None | 0 | C41132 |
| 2 | `mild` | Mild | 1 | C70666 |
| 3 | `moderate` | Moderate | 2 | C61376 |
| 4 | `severe` | Severe | 3 | C70667 |
| 5 | `very-severe` | Very severe | 4 | C103457 |

### `graded-interference` · Graded symptom · Interference
- Provenance: GST C206082. Score rule: `published-number-score`. No bound labels.

| Position | Value | Label | Published number | Provenance code |
|---|---|---|---|---|
| 1 | `not-at-all` | Not at all | 0 | C91213 |
| 2 | `a-little-bit` | A little bit | 1 | C91214 |
| 3 | `somewhat` | Somewhat | 2 | C91215 |
| 4 | `quite-a-bit` | Quite a bit | 3 | C91216 |
| 5 | `very-much` | Very much | 4 | C91217 |

### `graded-presence` · Graded symptom · Presence/Absence
- Provenance: GST C44183. Score rule: `graded-presence-score`. No bound labels.

| Position | Value | Label | Published number | Provenance code |
|---|---|---|---|---|
| 1 | `no` | No | 0 | C49487 |
| 2 | `yes` | Yes | 1 | C49488 |

### `dlwq-4` · Daily-living 4-point
- Provenance: none (local). Score rule: `(none)`. No bound labels.

| Position | Value | Label | Published number | Provenance code |
|---|---|---|---|---|
| 1 | `not-at-all` | Not at all | 1 | - |
| 2 | `slightly` | Slightly | 2 | - |
| 3 | `considerably` | Considerably | 3 | - |
| 4 | `extremely` | Extremely | 4 | - |

### `dlwq-7` · Daily-living 7-point
- Provenance: none (local). Score rule: `(none)`. Minimum label "Very poor", maximum label "Excellent".

| Position | Value | Label | Published number | Provenance code |
|---|---|---|---|---|
| 1 | `1` | 1 | 1 | - |
| 2 | `2` | 2 | 2 | - |
| 3 | `3` | 3 | 3 | - |
| 4 | `4` | 4 | 4 | - |
| 5 | `5` | 5 | 5 | - |
| 6 | `6` | 6 | 6 | - |
| 7 | `7` | 7 | 7 | - |

## 3. Sensors (79)

Every sensor is patient-reported (channel "PRO") and measures exactly one observable. Required = true on every question unless stated. For choice questions the answer options are the full option list of the named scale (each question keeps its own copy, with bound labels and score rule). "Signal" = signal rule attached to the question. Conditions refer to the first question of the same sensor.

### 3.1 Whole-instrument sensors (4, no questions)

| Sensor key | Name | Observable |
|---|---|---|
| `pain-visual` | Pain · visual scale | General pain |
| `anxiety-7item` | Anxiety · 7-item self-rating | Anxious |
| `mood-9item` | Depressive symptoms · 9-item self-rating | Depressive symptoms |
| `qol-whole` | Quality of life · DLWQ (whole instrument) | Global health status / quality of life (DLWQ) |

### 3.2 Symptom sensors with a recall period (37)

Questions are listed in asking order. Each question: id (internal name) — wording — answer format and scale — condition — signal. Scoring comes from the scale (published number) except where noted.

| Sensor key | Name | Observable | Questions |
|---|---|---|---|
| `fatigue-24h` | Fatigue · 24 hours | Fatigue | `severity` (Severity) — "In the last 24 hours, how severe was your fatigue, tiredness or lack of energy at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 24 hours, how much did fatigue, tiredness or lack of energy get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `nausea-24h` | Nausea · 24 hours | Nausea | `frequency` (Frequency) — "In the last 24 hours, how frequently did you feel nauseated?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 24 hours, how severe was your nausea at its worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `diarrhea-24h` | Diarrhea · 24 hours | Diarrhea | `frequency` (Frequency) — "In the last 24 hours, how frequently did you have loose or watery stools?" — single choice on `graded-frequency` — always shown — signal `graded-appearance` |
| `pain-24h` | General pain · 24 hours | General pain | `frequency` (Frequency) — "In the last 24 hours, how frequently did you have pain?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 24 hours, how severe was your pain at its worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance`<br>`interference` (Interference) — "In the last 24 hours, how much did your pain get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `sob-24h` | Shortness of breath · 24 hours | Shortness of breath | `severity` (Severity) — "In the last 24 hours, how severe was your breathlessness at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 24 hours, how much did your breathlessness get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `bruising-24h` | Bruising · 24 hours | Bruising | `presence` (Presence) — "In the last 24 hours, did you bruise easily?" — yes/no on `graded-presence` — always shown — signal none |
| `nosebleed-24h` | Nosebleed · 24 hours | Nosebleed | `frequency` (Frequency) — "In the last 24 hours, how frequently did you have nosebleeds?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 24 hours, how severe were your nosebleeds at their worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `chills-24h` | Chills · 24 hours | Chills | `frequency` (Frequency) — "In the last 24 hours, how frequently did you have shivering or shaking chills?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 24 hours, how severe were your shivering or shaking chills at their worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `sweating-24h` | Increased sweating · 24 hours | Increased sweating | `frequency` (Frequency) — "In the last 24 hours, how frequently did you have excessive sweating, by day or at night, unrelated to hot flushes?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 24 hours, how severe was your excessive sweating at its worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `coughing-24h` | Coughing · 24 hours | Coughing | `severity` (Severity) — "In the last 24 hours, how severe was your cough at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 24 hours, how much did your cough get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `palpitations-24h` | Heart palpitations · 24 hours | Heart palpitations | `frequency` (Frequency) — "In the last 24 hours, how frequently did you notice a pounding or racing heartbeat?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 24 hours, how severe was your pounding or racing heartbeat at its worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `headache-24h` | Headache · 24 hours | Headache | `frequency` (Frequency) — "In the last 24 hours, how frequently did you have a headache?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 24 hours, how severe was your headache at its worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance`<br>`interference` (Interference) — "In the last 24 hours, how much did your headache get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `dizziness-24h` | Dizziness · 24 hours | Dizziness | `severity` (Severity) — "In the last 24 hours, how severe was your dizziness at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 24 hours, how much did your dizziness get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `numbness-24h` | Numbness & tingling · 24 hours | Numbness & tingling | `severity` (Severity) — "In the last 24 hours, how severe was the numbness or tingling in your hands or feet at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 24 hours, how much did the numbness or tingling in your hands or feet get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `blurred-vision-24h` | Blurred vision · 24 hours | Blurred vision | `severity` (Severity) — "In the last 24 hours, how severe was your blurred vision at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 24 hours, how much did your blurred vision get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `swallowing-24h` | Difficulty swallowing · 24 hours | Difficulty swallowing | `severity` (Severity) — "In the last 24 hours, how severe was your difficulty swallowing at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance` |
| `voice-24h` | Voice quality changes · 24 hours | Voice quality changes | `presence` (Presence) — "In the last 24 hours, did your voice change?" — yes/no on `graded-presence` — always shown — signal none |
| `hoarseness-24h` | Hoarseness · 24 hours | Hoarseness | `severity` (Severity) — "In the last 24 hours, how severe was your hoarse voice at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance` |
| `other-24h` | Other symptoms · 24 hours | Other bothersome symptoms | `other-symptoms` (Other symptoms) — "In the last 24 hours, did you have any other troublesome symptoms that you would like to report to your care team?" — free text, long — score rule `free-text-score` — signal `free-text-reported` |
| `fatigue-7d` | Fatigue · 7 days | Fatigue | `severity` (Severity) — "In the last 7 days, how severe was your fatigue, tiredness or lack of energy at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did fatigue, tiredness or lack of energy get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `nausea-7d` | Nausea · 7 days | Nausea | `frequency` (Frequency) — "In the last 7 days, how frequently did you feel nauseated?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 7 days, how severe was your nausea at its worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `diarrhea-7d` | Diarrhea · 7 days | Diarrhea | `frequency` (Frequency) — "In the last 7 days, how frequently did you have loose or watery stools?" — single choice on `graded-frequency` — always shown — signal `graded-appearance` |
| `pain-7d` | General pain · 7 days | General pain | `frequency` (Frequency) — "In the last 7 days, how frequently did you have pain?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 7 days, how severe was your pain at its worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did your pain get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `sob-7d` | Shortness of breath · 7 days | Shortness of breath | `severity` (Severity) — "In the last 7 days, how severe was your breathlessness at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did your breathlessness get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `bruising-7d` | Bruising · 7 days | Bruising | `presence` (Presence) — "In the last 7 days, did you bruise easily?" — yes/no on `graded-presence` — always shown — signal none |
| `nosebleed-7d` | Nosebleed · 7 days | Nosebleed | `frequency` (Frequency) — "In the last 7 days, how frequently did you have nosebleeds?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 7 days, how severe were your nosebleeds at their worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `dizziness-7d` | Dizziness · 7 days | Dizziness | `severity` (Severity) — "In the last 7 days, how severe was your dizziness at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did your dizziness get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `numbness-7d` | Numbness & tingling · 7 days | Numbness & tingling | `severity` (Severity) — "In the last 7 days, how severe was the numbness or tingling in your hands or feet at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did the numbness or tingling in your hands or feet get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `swallowing-7d` | Difficulty swallowing · 7 days | Difficulty swallowing | `severity` (Severity) — "In the last 7 days, how severe was your difficulty swallowing at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance` |
| `voice-7d` | Voice quality changes · 7 days | Voice quality changes | `presence` (Presence) — "In the last 7 days, did your voice change?" — yes/no on `graded-presence` — always shown — signal none |
| `hoarseness-7d` | Hoarseness · 7 days | Hoarseness | `severity` (Severity) — "In the last 7 days, how severe was your hoarse voice at its worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance` |
| `anxious-7d` | Anxious · 7 days | Anxious | `frequency` (Frequency) — "In the last 7 days, how frequently did you feel anxious?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 7 days, how severe was your anxiety at its worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did your anxiety get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `discouraged-7d` | Discouraged · 7 days | Discouraged | `frequency` (Frequency) — "In the last 7 days, how frequently did you feel that nothing could lift your spirits?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 7 days, how severe were your feelings that nothing could lift your spirits at their worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did feeling that nothing could lift your spirits get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `sad-7d` | Sad · 7 days | Sad | `frequency` (Frequency) — "In the last 7 days, how frequently did you feel sad or unhappy?" — single choice on `graded-frequency` — always shown — signal `graded-appearance`<br>`severity` (Severity) — "In the last 7 days, how severe were your sad or unhappy feelings at their worst?" — single choice on `graded-severity` — shown only when `frequency` is not `never` — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did your sad or unhappy feelings get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `frequency` is not `never` — signal `graded-appearance` |
| `concentration-7d` | Concentration · 7 days | Concentration | `severity` (Severity) — "In the last 7 days, how severe were your problems concentrating at their worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did your problems concentrating get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `memory-7d` | Memory · 7 days | Memory | `severity` (Severity) — "In the last 7 days, how severe were your problems with memory at their worst?" — single choice on `graded-severity` — always shown — signal `graded-appearance`<br>`interference` (Interference) — "In the last 7 days, how much did your problems with memory get in the way of your usual daily activities?" — single choice on `graded-interference` — shown only when `severity` is not `none` — signal `graded-appearance` |
| `other-7d` | Other symptoms · 7 days | Other bothersome symptoms | `other-symptoms` (Other symptoms) — "In the last 7 days, did you have any other troublesome symptoms that you would like to report to your care team?" — free text, long — score rule `free-text-score` — signal `free-text-reported` |

Group sizes: the 24-hour group is 18 symptoms plus "Other symptoms · 24 hours" (19 sensors, composed by questionnaire A); the 7-day group is 17 symptoms plus "Other symptoms · 7 days" (18 sensors, composed by questionnaire B). No instructions text on these questions.

### 3.3 Vital-sign sensors (5)

One question each, required, one special answer `not-measured` ("Not measured"). Numeric answers have no minimum and no maximum. Units are UCUM codes; the unit symbol is shown to the patient where one exists.

| Sensor key | Name | Observable | Question id | Wording | Instructions | Format |
|---|---|---|---|---|---|---|
| `body-temperature` | Body temperature | Body temperature | `body-temperature` | What is your body temperature? | One decimal place. Select Not measured if you could not take it. | number, unit `[degF]`, symbol "°F", 1 decimal |
| `blood-pressure` | Blood pressure | Blood pressure | `blood-pressure` | What is your blood pressure? | Systolic over diastolic. | two numbers: "Systolic" (LOINC 8480-6) and "Diastolic" (LOINC 8462-4), both unit `mm[Hg]`, 0 decimals, no unit symbol |
| `heart-rate` | Heart rate | Heart rate | `heart-rate` | What is your heart rate? | - | number, unit `/min`, symbol "/min", 0 decimals |
| `oxygen-saturation` | Oxygen saturation | Oxygen saturation | `oxygen-saturation` | What is your oxygen saturation? | - | number, unit `%`, symbol "%", 0 decimals |
| `body-weight` | Body weight | Body weight | `body-weight` | What is your weight? | One decimal place. | number, unit `[lb_av]`, symbol "lb", 1 decimal |

(Unit symbols carry provenance from the unit-code system release 2026-09; the blood-pressure fields carry provenance from LOINC release 2026-09. Internal name of each question equals the sensor name.)

### 3.4 Daily-living questionnaire items (30 sensors)

Sensor key `dlwq-q<N>`, name "DLWQ · Q<N>", one required question with id `q<N>` and internal name `Q<N>`. Items 1 to 28 are single choice on `dlwq-4`; items 29 and 30 are single choice on `dlwq-7`. No score rule, no signal rule, no condition. The questionnaire is understood as covering the past week; items carry no recall prefix and the module stores no recall period.

| N | Wording | Observable measured | Scale |
|---|---|---|---|
| 1 | Is it difficult for you to carry heavy items, such as a full shopping bag or a suitcase? | Physical functioning (DLWQ) | `dlwq-4` |
| 2 | Is it difficult for you to walk a long distance? | Physical functioning (DLWQ) | `dlwq-4` |
| 3 | Is it difficult for you to walk a short distance outdoors? | Physical functioning (DLWQ) | `dlwq-4` |
| 4 | Do you have to spend part of the day lying down or sitting in a chair? | Physical functioning (DLWQ) | `dlwq-4` |
| 5 | Do you need assistance with eating, dressing, washing or using the toilet? | Physical functioning (DLWQ) | `dlwq-4` |
| 6 | Did your health problems limit your ability to work or to do daily tasks? | Role functioning (DLWQ) | `dlwq-4` |
| 7 | Did your health problems limit your hobbies or leisure activities? | Role functioning (DLWQ) | `dlwq-4` |
| 8 | Did you feel breathless? | Shortness of breath | `dlwq-4` |
| 9 | Did you experience pain? | General pain | `dlwq-4` |
| 10 | Did you have to take rests? | Fatigue | `dlwq-4` |
| 11 | Did you have difficulty sleeping? | Insomnia | `dlwq-4` |
| 12 | Did you feel physically weak? | Fatigue | `dlwq-4` |
| 13 | Did you have little appetite? | Decreased appetite | `dlwq-4` |
| 14 | Did you feel sick to your stomach? | Nausea | `dlwq-4` |
| 15 | Did you throw up? | Vomiting | `dlwq-4` |
| 16 | Did you have difficulty with constipation? | Constipation | `dlwq-4` |
| 17 | Did you have loose stools? | Diarrhea | `dlwq-4` |
| 18 | Did you feel worn out? | Fatigue | `dlwq-4` |
| 19 | Did pain get in the way of your daily activities? | General pain | `dlwq-4` |
| 20 | Was it hard to concentrate, for example while reading or watching a programme? | Concentration | `dlwq-4` |
| 21 | Did you feel on edge? | Emotional functioning (DLWQ) | `dlwq-4` |
| 22 | Did you feel worried? | Emotional functioning (DLWQ) | `dlwq-4` |
| 23 | Did you feel short-tempered? | Emotional functioning (DLWQ) | `dlwq-4` |
| 24 | Did you feel low in mood? | Emotional functioning (DLWQ) | `dlwq-4` |
| 25 | Did you have trouble remembering things? | Memory | `dlwq-4` |
| 26 | Did your health or treatment disrupt your family life? | Social functioning (DLWQ) | `dlwq-4` |
| 27 | Did your health or treatment disrupt your social activities? | Social functioning (DLWQ) | `dlwq-4` |
| 28 | Did your health or treatment cause you money problems? | Financial difficulties (DLWQ) | `dlwq-4` |
| 29 | How would you rate your overall health over the past week? | Global health status / quality of life (DLWQ) | `dlwq-7` |
| 30 | How would you rate your overall quality of life over the past week? | Global health status / quality of life (DLWQ) | `dlwq-7` |

### 3.5 Pending screening sensors (3)

Each holds one provisional placeholder question: id `provisional-placeholder`, internal name "Provisional placeholder", required, free text long, no score rule, no signal rule. Wording: "Provisional placeholder: the <instrument> questions are pending."

| Sensor key | Name | Observable | <instrument> |
|---|---|---|---|
| `screen-a` | Screening instrument A (pending instrument) | Screening instrument A (pending instrument) | Screening instrument A |
| `screen-b` | Screening instrument B (pending instrument) | REM sleep behavior disorder | Screening instrument B |
| `screen-c` | Screening instrument C (pending instrument) | Visual hallucinations | Screening instrument C |

Sensor to observable pairing is as given in every table above; in summary the 4 whole-instrument sensors measure General pain, Anxious, Depressive symptoms and Global health status / quality of life (DLWQ).

## 4. Modules (12) and their composition

Every module is channel "PRO". Blocks are ordered from position 0 without gap; required = yes unless listed optional. A sensor is composed at most once per module.

| # | Key | Name | Description | Recall period | Late signal | Missed signal |
|---|---|---|---|---|---|---|
| 1 | `symptom-monitoring` | Symptom monitoring | Regular collection of the symptoms the patient reports along the care pathway. | - | - | - |
| 2 | `pro-questionnaires` | PRO questionnaires | Patient-reported outcome questionnaires scheduled along the care pathway. | - | - | - |
| 3 | `vitals` | Vital signs | Measurement of vital signs (temperature, blood pressure, heart rate, oxygen saturation, weight) over the follow-up period. | - | - | - |
| 4 | `laboratory-tests` | Laboratory tests | Results of the laboratory tests that monitor the treatment. | - | - | - |
| 5 | `current-treatment` | Current treatment | - | - | - | - |
| 6 | `patient-education` | Therapeutic patient education | - | - | - | - |
| 7 | `appointments` | Appointments | - | - | - | - |
| 8 | `messaging` | Messaging | - | - | - | - |
| 9 | `symptoms-a` | Symptom questionnaire A | - | 24 hours | MODERATE | SEVERE |
| 10 | `symptoms-b` | Symptom questionnaire B | - | 7 days | MODERATE | SEVERE |
| 11 | `daily-living` | Daily Living and Wellbeing Questionnaire (30 items) | - | - | - | - |
| 12 | `neuro-screening` | Neurological screening | Provisional placeholder content: the texts of the screening instruments are pending. | - | - | - |

Modules 1 to 8 are listed in their original order (the first eight rows are the original ones); modules 9 to 12 are the program modules. Modules 4 to 8 have no composition.

### `symptom-monitoring` · Symptom monitoring (3 blocks)
| Position | Sensor key | Sensor name | Required |
|---|---|---|---|
| 0 | `diarrhea-24h` | Diarrhea · 24 hours | yes |
| 1 | `nausea-24h` | Nausea · 24 hours | yes |
| 2 | `fatigue-24h` | Fatigue · 24 hours | yes |

### `symptoms-a` · Symptom questionnaire A (19 blocks)
| Position | Sensor key | Sensor name | Required |
|---|---|---|---|
| 0 | `fatigue-24h` | Fatigue · 24 hours | yes |
| 1 | `nausea-24h` | Nausea · 24 hours | yes |
| 2 | `diarrhea-24h` | Diarrhea · 24 hours | yes |
| 3 | `pain-24h` | General pain · 24 hours | yes |
| 4 | `sob-24h` | Shortness of breath · 24 hours | yes |
| 5 | `bruising-24h` | Bruising · 24 hours | yes |
| 6 | `nosebleed-24h` | Nosebleed · 24 hours | yes |
| 7 | `chills-24h` | Chills · 24 hours | yes |
| 8 | `sweating-24h` | Increased sweating · 24 hours | yes |
| 9 | `coughing-24h` | Coughing · 24 hours | yes |
| 10 | `palpitations-24h` | Heart palpitations · 24 hours | yes |
| 11 | `headache-24h` | Headache · 24 hours | yes |
| 12 | `dizziness-24h` | Dizziness · 24 hours | yes |
| 13 | `numbness-24h` | Numbness & tingling · 24 hours | yes |
| 14 | `blurred-vision-24h` | Blurred vision · 24 hours | yes |
| 15 | `swallowing-24h` | Difficulty swallowing · 24 hours | yes |
| 16 | `voice-24h` | Voice quality changes · 24 hours | yes |
| 17 | `hoarseness-24h` | Hoarseness · 24 hours | yes |
| 18 | `other-24h` | Other symptoms · 24 hours | no |

### `symptoms-b` · Symptom questionnaire B (18 blocks)
| Position | Sensor key | Sensor name | Required |
|---|---|---|---|
| 0 | `fatigue-7d` | Fatigue · 7 days | yes |
| 1 | `nausea-7d` | Nausea · 7 days | yes |
| 2 | `diarrhea-7d` | Diarrhea · 7 days | yes |
| 3 | `pain-7d` | General pain · 7 days | yes |
| 4 | `sob-7d` | Shortness of breath · 7 days | yes |
| 5 | `bruising-7d` | Bruising · 7 days | yes |
| 6 | `nosebleed-7d` | Nosebleed · 7 days | yes |
| 7 | `dizziness-7d` | Dizziness · 7 days | yes |
| 8 | `numbness-7d` | Numbness & tingling · 7 days | yes |
| 9 | `swallowing-7d` | Difficulty swallowing · 7 days | yes |
| 10 | `voice-7d` | Voice quality changes · 7 days | yes |
| 11 | `hoarseness-7d` | Hoarseness · 7 days | yes |
| 12 | `anxious-7d` | Anxious · 7 days | yes |
| 13 | `discouraged-7d` | Discouraged · 7 days | yes |
| 14 | `sad-7d` | Sad · 7 days | yes |
| 15 | `concentration-7d` | Concentration · 7 days | yes |
| 16 | `memory-7d` | Memory · 7 days | yes |
| 17 | `other-7d` | Other symptoms · 7 days | no |

### `vitals` · Vital signs (5 blocks)
| Position | Sensor key | Sensor name | Required |
|---|---|---|---|
| 0 | `body-temperature` | Body temperature | yes |
| 1 | `blood-pressure` | Blood pressure | no |
| 2 | `heart-rate` | Heart rate | no |
| 3 | `oxygen-saturation` | Oxygen saturation | no |
| 4 | `body-weight` | Body weight | no |

### `daily-living` · Daily Living and Wellbeing Questionnaire (30 items) (30 blocks)
Positions 0 to 29 are `dlwq-q1` to `dlwq-q30` in order, all required.

### `neuro-screening` · Neurological screening (3 blocks)
| Position | Sensor key | Sensor name | Required |
|---|---|---|---|
| 0 | `screen-a` | Screening instrument A (pending instrument) | yes |
| 1 | `screen-b` | Screening instrument B (pending instrument) | yes |
| 2 | `screen-c` | Screening instrument C (pending instrument) | yes |

Questionnaires A and B share no sensor: A uses only 24-hour sensors, B only 7-day sensors, 37 distinct sensors in all.

## 5. Grade scales (3)

| Key | Name | Bands (min, max, grade) |
|---|---|---|
| `graded-0-4` | Graded symptom · 0 to 4 | (0,0,NONE); (1,1,NORMAL); (2,2,MODERATE); (3,3,SEVERE); (4,4,EXTREME) |
| `presence-0-1` | Presence · 0 or 1 | (0,0,NONE); (1,1,NORMAL) |
| `info-when-present` | Info when present · 0 or 1 | (0,0,NONE); (1,1,INFO) |

## 6. Score rules (3)

| Key | Name | Scores by | Grade scale | Status scores |
|---|---|---|---|---|
| `published-number-score` | Published number | option (the answer option's published number) | `graded-0-4` | skipped = 0; not asked = 0 |
| `graded-presence-score` | Graded symptom · presence | option | `presence-0-1` | skipped = 0; not asked = 0 |
| `free-text-score` | Free text filled | filled (1 when the text is non-blank, else 0) | `info-when-present` | none |

## 7. Signal rules (3)

A rule covers one grade scale and holds ordered clauses: "when the current grade is X (and optionally the previous capture read one of Y) raise signal level Z". "UNANSWERED" means that no previous answer exists: the previous capture read is the last capture of the same module the patient answered (expired and missed captures are skipped), and UNANSWERED applies when there is none or when the question is absent from it.

| Key | Name | Covers | Clauses in order | Description |
|---|---|---|---|---|
| `graded-appearance` | Graded symptom · appearance or worsening | `graded-0-4` | 1) current EXTREME raise EXTREME; 2) current SEVERE raise SEVERE; 3) current MODERATE and previous NONE or UNANSWERED raise MODERATE | Raises the answer's grade on a severe or extreme answer. Raises MODERATE on a moderate answer when the previous capture read NONE or had no answer. A normal answer, and a moderate one that follows a normal or moderate one, raise nothing. |
| `free-text-reported` | Free text · something reported | `info-when-present` | 1) current INFO raise INFO | Raises INFO when the free-text answer reports something. A blank answer raises nothing. |
| `graded-threshold` | Graded symptom · threshold | `graded-0-4` | 1) current EXTREME raise EXTREME; 2) current SEVERE raise SEVERE; 3) current MODERATE raise MODERATE (previous grade ignored) | Raises the answer's grade on a moderate, severe or extreme answer, whatever the previous capture read. Any other answer raises nothing. Attached to no question. |

Late and missed signals: a questionnaire that is overdue raises its module's late level (MODERATE for questionnaires A and B); one that is never answered raises its missed level (SEVERE). No other module has either.

## 8. Program templates (9)

| # | Key | Name | Description | Time zone | Set |
|---|---|---|---|---|---|
| 1 | `chemotherapy` | Chemotherapy follow-up | Patients on chemotherapy: weekly monitoring of symptoms and tolerance during the treatment. | none | demo |
| 2 | `immunotherapy` | Immunotherapy follow-up | Monitoring of immune-related adverse events throughout the immunotherapy. | none | demo |
| 3 | `radiotherapy` | Radiotherapy follow-up | Follow-up of the effects of radiotherapy during and after the sessions. | none | demo |
| 4 | `surgery` | Cancer surgery · preparation and recovery | - | none | demo |
| 5 | `supportive` | Supportive care | Support for the patient's needs alongside the cancer treatment. | none | demo |
| 6 | `surveillance` | Post-treatment surveillance | - | none | demo |
| 7 | `palliative` | Palliative care | - | none | demo |
| 8 | `rehabilitation` | Cancer rehabilitation | - | none | demo |
| 9 | `qol-followup` | Quality of Life follow-up · ePRO follow-up | Electronic patient-reported follow-up over 367 days, anchored on the treatment infusion. | America/Los_Angeles | reference |

Templates 1 to 8 have no scenario. Template 9 has four scenarios, described below.

### 8.1 Conventions of the Quality of Life follow-up program

- A shift is (amount, unit, basis): every one here is a whole number of **calendar days**. Negative = before.
- Every request names a module and a window. A window has an open shift (relative to the control date, see below), a close rule and a time of day. Every window opens at **10:00** in the program time zone (`America/Los_Angeles`); no window has a closing time of day.
- Close rule `at-next(atMost N days)`: the window closes when the next occurrence of the same request opens (next control date), but no later than N calendar days after the control date. Close rule `offset(N days)`: closes N days after the control date. At-next is used wherever another occurrence follows; the last milestone uses a fixed offset.
- Steps chain: the first step of a scenario starts from the anchor date, each next step from where the previous one ended (an explicit step ends on its last control date, a periodic step at its origin plus its length).
- Explicit step: a list of control points, each with an offset from the step's origin (control date = origin + offset; every explicit step here is the first of its scenario, so its origin is the anchor date), an optional occurrence name and one or more requests. Periodic step: one control repeated every N days from the step's origin (the anchor for the first step, the end of the previous step otherwise), for a total length of L days counted from that origin (so ceil(L/N) occurrences starting at offset 0 from the origin unless a start shift is set; none is set), with an optional step label.
- Scenario ids are pinned in this order (ascending): `baseline`, `infusion-follow-up`, `vitals-weekly`, `milestones`. Control ids are unique across the whole program.
- Module keys used here: `symptoms-a` (Symptom questionnaire A), `symptoms-b` (Symptom questionnaire B), `vitals` (Vital signs), `daily-living` (Daily Living and Wellbeing Questionnaire), `neuro-screening` (Neurological screening).

### 8.2 Scenarios

**Scenario 1 `baseline` · "Baseline before lymphodepletion"**
- Anchor: patient event, type `cure`, sub-type `lymphodepletion`.
- One explicit step (no label), one control point: control id `baseline`, occurrence name "Baseline assessment set", offset -3 days.
- Requests (same window for both): `symptoms-a`, then `vitals`. Window: opens -2 days, at 10:00; closes at-next, at most 14 days.

**Scenario 2 `infusion-follow-up` · "Symptom follow-up after the treatment infusion"**
- Anchor: patient event, type `cure`, sub-type `treatment-infusion`.
- Step 1, periodic, label "Early follow-up (questionnaire A)": every 1 day, lasts 36 days; control id `daily-a`, occurrence name "Daily Symptom A"; request `symptoms-a`; window opens 0 days at 10:00, closes at-next at most 1 day.
- Step 2, periodic, label "Late follow-up (questionnaire B)": every 7 days, lasts 54 days; control id `weekly-b`, occurrence name "Weekly Symptom B"; request `symptoms-b`; window opens 0 days at 10:00, closes at-next at most 6 days.
- Neither series has a start shift or an ending event. Series 1 starts on the anchor day and falls on days 0 to 35; series 2 starts where series 1 ends (day 36) and falls on days 36, 43, 50, 57, 64, 71, 78 and 85.

**Scenario 3 `vitals-weekly` · "Weekly vital signs, Day 0 to Day 35"**
- Anchor: patient event, type `cure`, sub-type `treatment-infusion`.
- One periodic step (no label): every 7 days, lasts 36 days; control id `weekly-vitals`, occurrence name "Weekly vital signs"; request `vitals`; window opens 0 days at 10:00, closes at-next at most 6 days. Occurrences fall on day 0, 7, 14, 21, 28, 35.

**Scenario 4 `milestones` · "Quality of life and neurological screening milestones"**
- Anchor: patient event, type `cure`, sub-type `treatment-infusion`.
- One explicit step (no label), six control points in this order:

| Control id | Occurrence name | Offset (days) | Requests in order | Window open (days, 10:00) | Close rule |
|---|---|---|---|---|---|
| `baseline-d0` | (none) | -8 | `daily-living`, `neuro-screening` | -2 | at-next, at most 42 days |
| `d35` | Day +35 assessment set | 35 | `daily-living`, `neuro-screening` | 0 | at-next, at most 54 days |
| `m3` | Month 3 | 90 | `symptoms-b`, `daily-living`, `neuro-screening` | 0 | at-next, at most 89 days |
| `m6` | Month 6 | 180 | `symptoms-b`, `daily-living`, `neuro-screening` | 0 | at-next, at most 89 days |
| `m9` | Month 9 | 270 | `symptoms-b`, `daily-living`, `neuro-screening` | 0 | at-next, at most 89 days |
| `m12` | Month 12 | 360 | `symptoms-b`, `daily-living`, `neuro-screening` | 0 | offset 7 days |

All requests of one control point share the same window. The program covers 367 days (the last window closes 7 days after day 360).

## 9. Reference set and demo set

The seed provisions every Sensor and Module as a draft: it records no published revision. Publication is a library capability, never a precondition of the seeded catalogue: a request may name any existing Module, published or not; a signal rule may be attached to a seeded question whether or not its Sensor is published; a clinical trial may reference any Program Template. Program Templates have no publication state.


- **Reference set**: template `qol-followup` and its 4 scenarios; modules `symptoms-a`, `symptoms-b`, `vitals`, `daily-living`, `neuro-screening` (every module one of its requests names) with all their blocks; the sensors those blocks compose (75 sensors: 37 symptom, 5 vital, 30 daily-living, 3 screening); all 6 response scales; the observables those sensors measure (see below).
- **Demo set**: templates 1 to 8; modules `symptom-monitoring`, `pro-questionnaires`, `laboratory-tests`, `current-treatment`, `patient-education`, `appointments`, `messaging` with their 3 blocks (all in `symptom-monitoring`); the 4 whole-instrument sensors; the observables no reference sensor measures; no response scale.
- Note: `symptom-monitoring` composes `diarrhea-24h`, `nausea-24h`, `fatigue-24h`, which are reference sensors (a demo block may point at a reference sensor, and the splitting rule applies to blocks by module, not by sensor).
- Demo-only observables (9): Hand-foot syndrome; Radiation skin reaction; Depressive symptoms; Fever; Absolute neutrophil count (ANC); Platelet count; Hemoglobin; Plasma uracil (DPD status); Pre-cycle blood test.
- Reference observables: the other 42.
