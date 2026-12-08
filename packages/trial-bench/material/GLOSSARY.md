# GLOSSARY: canonical vocabulary of the T001..T140 set

Each entry: canonical name, exact values or rule, and the S-ticket that introduces it (later tickets that extend it in brackets). It describes the set as it stands after the owner decisions (OWNER-DECISIONS.md) and the settled decisions (DECISIONS.md). Where this file and a ticket disagree, the ticket is the defect.

Removed from the product and absent from every ticket (owner decisions D1, D2, D7): routine care and the inclusion context (`ROUTINE` / `CLINICAL_TRIAL`), referring structures of a patient, the prescribing physician, the referring telemonitoring operator and every gate built on them; one-time codes (e-mail or SMS), SMS login links, phone-number sign-in, trusted-IP bypass, account lockout, rate limits on phone submissions, quick unlock; the back-office Program Template builder and inspector, published Program Template revisions and any Program Template status. The product is web only: no native app, PIN, biometrics, push notification or app store.

## 1. Applications and actors

| Term | Meaning | Introduced |
|---|---|---|
| Back-office | Web app for back-office users: organizations, structures, practitioners, deployed clinical trials. | T001 |
| Back-office user | Any authenticated back-office user. No roles, no permissions: every back-office user has full access. | T001 |
| Practitioner app | Web app for practitioners. Its first screen is the Patients view (T043). | T020 |
| Patient app | Patient web app: activation, password, consent, sign-in, Journal, questionnaires. | T053 |
| Developer operation | A provisioning operation or seed reserved to developers, with no screen. Used for catalog trials, Observables, Sensors, Modules, Program Templates, the event type referential, scores, grades, weighted-sum rules and signal rules, and for associating Program Templates with a catalog trial (that one reserved to back-office users, T078). | T026 (T061-T068, T078, T103-T112) |
| Practitioner | Platform-wide professional identity, not tied to one organization. | T012 |
| Patient | Person followed by the platform. Always enrolled in exactly one clinical trial at creation; belongs to one referring organization and one therapeutic area. | T042 |
| The platform | Setter of a review status set automatically; displayed as "the platform", with "New signal detected" on demand. | T123 (T124) |
| Caregiver, curator, HCP | Source words never used in the tickets: a caregiver acting in the practitioner app is a practitioner; a curator is a developer operation. | - |

## 2. Organizations and structures

| Term | Values / rule | Introduced |
|---|---|---|
| Organization | Fields in order: Name (mandatory, unique by name-matching, also on edit), National ID (optional; France: "Legal entity ID" + "Geographic site ID"; other countries: one free text), Country (mandatory, default France), Timezone (mandatory, IANA, default Europe/Paris), Establishment Type (optional), Group (optional, shared, added live). | T001, T002 |
| Organization status | `DRAFT` at creation; `DRAFT` -> `ACTIVE` (all mandatory fields filled); `ACTIVE` -> `SUSPENDED`; `ACTIVE` / `SUSPENDED` -> `ARCHIVED`; `SUSPENDED` / `ARCHIVED` -> `ACTIVE` (no cascade); any status -> hard delete, only with no member. Never back to `DRAFT`. Suspend / archive cascade the same status onto every structure and every deployed clinical trial. | T001, T003, T010 (T026) |
| Member of an organization | A practitioner affiliated to one of its structures or to a clinical trial deployed in it, or a patient whose referring organization it is. Blocks the hard delete; message "Cannot delete: X practitioners and Y patients are still associated with this organization. Detach them first." | T010, T038 |
| Country list | France, Germany, Belgium, Canada, Spain, United States, Italy, United Kingdom (practitioners list them in the order France, Belgium, Germany, Canada, Spain, United States, Italy, United Kingdom). | T002, T012 |
| Establishment Type list | Private Practice, CHU, CLCC, CH, Private Clinic, ESPIC, HIA, HAD, ARS, EPSM, CHS, CMP, Other. Private Practice assigns no IPP. | T002 |
| Structure | Functional unit of exactly one organization. Name (mandatory, unique in the organization by name-matching), Therapeutic area (mandatory from creation, frozen once the structure leaves `DRAFT`; name only before T039, which gives every structure already out of `DRAFT` the area Oncology). No patient is ever associated to a structure. | T006, T007 (T039) |
| Structure status | Same four values. `DRAFT` -> `ACTIVE` gated by mandatory fields AND parent organization `ACTIVE`; reactivation gated the same way; hard delete only when no practitioner is affiliated. | T008, T009 |
| Therapeutic area | Ordered list, extendable by a developer: Oncology (1), Psychiatry (2), Gastroenterology (3); each with a short label and a rank. | T039 (T040) |
| Lifecycle history | Every status transition and every hard delete records the acting user and the timestamp. | T003 |

## 3. Practitioners, affiliations, invitations

| Term | Values / rule | Introduced |
|---|---|---|
| Practitioner fields | Country of practice (mandatory, default France), Practice last name and first name (mandatory), National identifier (optional; France: exactly 11 digits), Profession, Specialty, Category (optional strict lists), Login email (mandatory, unique), Favorite language (mandatory, one of 9 locales), Phone country code, Phone number, Secure messaging email (T013), Billing number, Practice mode. Identity source always manual. | T012, T013 |
| Locales | fr-FR, fr-BE, fr-CA, en-GB, en-US, nl-NL, es-ES, it-IT, de-DE, stored as code, shown by language name. | T012 |
| Category list / Practice mode list | Public agent, Civilian, Civil servant, Student, Military / Self-employed, Salaried, Volunteer. | T012 |
| Named with profession | "<first name> <last name>, <profession>" (for example "Jane Doe, Nurse coordinator"); with no profession, "<first name> <last name>" alone. | T012 (T122) |
| Practitioner status | `NOT_INVITED` at creation -> `INVITATION_PENDING` (invitation sent, T017) -> `ACTIVE` (first authenticated access through the invitation, T020); `ACTIVE` -> `SUSPENDED`; `ACTIVE` / `SUSPENDED` -> `ARCHIVED`; `SUSPENDED` / `ARCHIVED` -> `ACTIVE`; any status -> hard delete. `INVITATION_PENDING` is shown with the invitation date (dd/mm/yyyy). | T012, T014, T017, T020 |
| Practitioner role | Prescriber, Telemonitoring operator, Clinical research associate, Admin. Same four on structure and trial affiliations. Only effect in the set: the non-blocking "last Prescriber" warnings on dissociation. | T016 (T019, T036) |
| Affiliation | Practitioner and structure (T016) or practitioner and deployed clinical trial (T031, T033), with at least one role and an affiliation date (dd/mm/yyyy). Created whatever the target status. | T016, T031 |
| Needs-attention dot | On the practitioner's "Structures" item while the practitioner has no affiliation to an `ACTIVE` structure (and, from T036, none to a clinical trial `ACTIVE` in its organization). | T015 (T036) |
| Ready to invite | Status `NOT_INVITED` or `INVITATION_PENDING` AND at least one affiliation to an `ACTIVE` structure (from T035: or to a clinical trial `ACTIVE` in its organization); read on the practitioner, never on the row. | T017 (T035) |
| Practitioner invitation | E-mail with a link to the activation pages, valid 10 days, single use. Action "Invite" (`NOT_INVITED`) / "Resend" (`INVITATION_PENDING`); "Save & Send" / "Save & Resend" on the General tab. | T017, T020 |

## 4. Clinical trials

| Term | Values / rule | Introduced |
|---|---|---|
| Catalog trial | Protocol provisioned by developer operation: name (unique), one therapeutic area, data regime, ordered control arms (0..n), catalog status. No catalog screen. Seed: AURORA-2 (Oncology, de-identified data, `ACTIVE`, arms "Cohort 1" to "Cohort 4"), BOREAL-1 (Oncology, no restriction on the data, `ACTIVE`, arms "Arm A, enhanced remote monitoring", "Arm B, standard follow-up"). | T026 |
| Catalog trial status | `DRAFT`, `ACTIVE`, `ARCHIVED`. | T026 |
| Data regime | "de-identified data" (de-identification flag set: reduced identity) or "no restriction on the data" (whole identity). | T026 (T042) |
| Deployment (deployed clinical trial) | Catalog trial in one organization, at most one per pair. `DRAFT` at creation -> `ACTIVE` (catalog trial `ACTIVE` AND organization `ACTIVE`; never back); `SUSPENDED` / `ARCHIVED` only through the organization cascade, no reactivation; hard delete when no practitioner and no ongoing participation is attached. Sections: General (T029), Members (T030), Programs and Modules (T078). | T026, T027, T028, T037 |
| Program association | A catalog trial references Program Templates (whole trial, no arm, by reference, any template, no duplicate, no removal). Seed: the Quality of Life follow-up program with AURORA-2. | T078 |
| Participation | Patient in a trial: trial, clinical trial identifier (mandatory, unique per trial across organizations), control arm (when declared), state Ongoing (only value), start day. Exactly one per patient. Corrections kept as history, not displayed. | T042, T046, T047 |

## 5. Practitioner reach and patients

| Term | Values / rule | Introduced |
|---|---|---|
| Active attachment | Affiliation to an `ACTIVE` structure; affiliation to a trial whose deployment is `ACTIVE` and whose catalog trial is not `ARCHIVED`. Before T052 only `ACTIVE` structure affiliations open areas and organizations. | T040 (T052) |
| Active therapeutic area | Exactly one per practitioner, among the areas their active attachments give; saved on the account; fallback at sign-in: first reachable area by rank; none when no attachment is active ("No active affiliation"). | T040 |
| Organizations reached | Organizations where the practitioner holds an `ACTIVE` structure of the active area or (from T052) an active trial attachment of that area. | T040 (T052) |
| Patient visibility | A practitioner reaches a patient whose referring organization the active area reaches and whose stored therapeutic area is the active one. Any read outside it is answered exactly like an unknown identifier. | T043, T044 |
| Whole identity | Birth name, birth first name, date of birth (dd/mm/yyyy, 18 or more), sex; optional usage name, used first name, birth first names, IPP; France only: birth place, NIR (15 digits) or "This patient has no NIR". Duplicate-identity prevention on birth name, birth first name, date of birth, sex. | T042 |
| Reduced identity | "1st letter of the birth name", "1st letter of the birth first name" (one character each), "Month and year of birth" (mm/yyyy, adult once the last day of the month is 18 years past), sex. No IPP, no duplicate prevention. | T042, T045 |
| Sex | Male, Female, Unknown. | T042 |
| Used name | Used last name + used first name, each falling back to the birth one. | T044 |
| IPP | Patient number in the organization, unique in it, absent for Private Practice organizations. | T042 |
| Care team | The clinical trial the patient is enrolled in, as it runs in the referring organization; practitioners in charge = practitioners affiliated to that trial there. Referring organization read-only. | T048 |
| Patient account status | `NOT_INVITED` at creation -> `INVITATION_PENDING` (invitation sent, T050) -> `ACTIVE` (invitation link followed, T053). No other value exists. | T042, T049 (T050, T053) |
| Patient invitation | Criteria: contactable e-mail, phone number, preferred language, care team (satisfied by the enrollment). Channels e-mail and / or SMS (at least one), one identical link, generic message. The link does not expire and activates once. | T050, T053 |
| Patient time zone | The referring organization's Timezone, derived at creation; the care pathway opened at the first program activation takes it and keeps it. | T042, T079 |

## 6. Authentication and consent

| Term | Values / rule | Introduced |
|---|---|---|
| Platform password policy | At least 12 characters, 1 upper-case, 1 lower-case, 1 digit, 1 special character. Applies to practitioners and patients. | T020 (T054, T058) |
| Practitioner sign-in | E-mail and password; generic error; disabled account refused. | T021 |
| Practitioner reset link | E-mailed, valid 10 minutes, single use; option to sign out other devices. | T022 |
| Practitioner session | Short access token (example 10 minutes) renewed in the background, idle limit 24 hours, hard cap 7 days after the last full sign-in; log-out with confirmation. | T023, T024 |
| Patient sign-in | E-mail address the account is identified by (the one recorded at invitation) and password, on the identity provider's page. | T053, T057 |
| Patient reset link | E-mailed, valid 5 minutes, single use. | T058 |
| Patient sign-out | Per browser, never global. | T059 |
| Consent | Type `TERMS_AND_PRIVACY` (terms of service + privacy policy). Append-only acceptance records (type, moment, account identifier), no document version. Status `PENDING` derived from the absence of an acceptance, `ACCEPTED` once one exists. A gate blocks the app while pending. Before T060: a pending record stored at patient profile creation (or at the first profile read for a patient holding no record), practitioner re-consent by a developer operation arming a pending record; T060 deletes stored pending records. | T025 (practitioner), T055, T056 (patient) (T060) |

## 7. Catalogue (libraries)

| Term | Values / rule | Introduced |
|---|---|---|
| Observable | Clinical concept; unique name; 0..n codings (system, code, display), "local" when none. 51 seeded. | T061 |
| Channel | `pro`, `bio`, `clinro`, `wearable`, `calpro`. | T062 |
| Sensor | Captures one Observable through one channel; PRO Sensors have 0..n ordered questions (0 only for whole-instrument sensors). Status `draft` / `ready` (`ready` once a revision is published). 79 seeded, all `draft`. | T062 |
| Response formats | single choice, multiple choice, yes / no, numeric value, dual numeric entry, free text (short / long, optional maximum length), date. | T062 |
| Special answer | Label + stored value; seeded only as "Not measured" / `not-measured` on the five vital-sign questions. | T063 |
| Module | Ordered blocks of one channel: question blocks pinning a Sensor (its revision when it has one, the Sensor otherwise), editorial blocks on PRO. Status `draft` / `ready`. Optional recall period (hours or days, T065), late level (T113), missed level (T114). 12 seeded, all `draft`. | T064 |
| Published revision | Immutable numbered copy of a Sensor or Module with author and timestamp. Never a precondition of the seeded catalogue. | T062, T064 |
| Event type referential | `cure` (sub-types `lymphodepletion` "Lymphodepletion cure", `treatment-infusion` "Treatment infusion"), `surgery`, `radiotherapy-session`; label, aliases (e.g. "chemo"), family. Picker: sub-types under their type, types without sub-types under "Other types". | T066 (T070) |
| Program Template | Library model provisioned by developer operation: name, description, technical identifier, optional IANA time zone, transition triggers; scenarios -> steps -> control points -> requests. No status, no publication, no revision, no screen. 9 seeded (8 demo without scenario + `qol-followup`). | T067, T068 |
| Reference program | `qol-followup`, "Quality of Life follow-up · ePRO follow-up" ("the Quality of Life follow-up program"), America/Los_Angeles, scenarios `baseline`, `infusion-follow-up`, `vitals-weekly`, `milestones`, 367 days, every window opening at 10:00. | T068 |
| Anchor kinds | Closed union: program activation, patient event (type + optional sub-type), patient enrollment, fixed date. | T067 |
| Step | `explicit` (control points with stable id, offset from the step's origin, optional occurrence name) or `periodic` (`every`, optional `startsAt`, bound `lasts` XOR `until`). Steps chain: first from the anchor date, next from where the previous ended (explicit: last control point date; periodic: origin + `lasts`). Rank k at origin + startsAt + k x every while strictly before origin + `lasts`. | T067, T082, T083 |
| Request | A Module (existing, published or not) + a window (+ optional reminders) on a control point; a Module at most once per control point. | T067 |
| Window | `open` offset from the control point date; close = offset, anchor event, or `at-next` with a mandatory `atMost` (closes at the next opening of the same Module for the patient, any step or scenario, never later than `atMost` after the control point date; before T089: optional fallback for an occurrence with no next one, and with neither the window stays open until a next opening is planned); optional opening / closing time of day read in the Program Template time zone. | T067, T084, T085 |
| Reminder | First delay from the opening, interval, optional total count; durations in hours, days, weeks or months; interval required when count is above 1 or not set; the chain fits in the window (checked when the Program Template is provisioned). | T067, T088 |

## 8. Programs on a patient and capture lifecycle

| Term | Values / rule | Introduced |
|---|---|---|
| Program (patient) | A Program Template of the patient's trial, activated manually by a practitioner affiliated to the `ACTIVE` deployment of that trial in the patient's organization. At most one per patient; only state: active; no undo. Keeps what the template planned at activation. Shown through the "Programs" button and programs inspector of the record. | T079 (T080, T081, T083) |
| Care pathway | Opened at the first activation in the patient's time zone, keeps it. | T079 |
| Capture | One occurrence of a request for one patient. No capture before the window opens; `AVAILABLE` (window open), `FULFILLED` (content provided), `EXPIRED` (available, window closed with no content), `CANCELED` (no longer owed while available), `MISSED` (window closed before it could become available). Final, except content given in time still fulfils an `EXPIRED` or `CANCELED` capture. Before T101: `PENDING` / `SENT` / `RECEIVED` / `EXPIRED` / `MISSED` / `CANCELED` / `SUPERSEDED` (a cancelled event's `SENT` capture stays answerable until it expires). | T086 (T101) |
| Late capture | `AVAILABLE` capture whose control point date has passed; announced "late" (from T101; before it, only an answer is recorded on time or late). | T086, T101 (T113) |
| Control point status (agenda) | `canceled` (anchoring event cancelled, or no capture owed); else `open` (an owed capture not created yet or `AVAILABLE`); else `complete` (all `FULFILLED`), `missed` (none `FULFILLED`), `partial` (some). Agenda polls every 3 s, gives up after 30 s. | T090 |
| Agenda | Practitioner app, reached from the patient record: monthly calendar opening on today's month, previous / next month navigation, one card per event on its planned day (type or sub-type, time range); completed by T072 (first day of the week by locale, overflow, "Today", selection). | T069 (T072, T090) |
| Patient event | Type (+ sub-type), day, optional start / end time (end after start), optional description; added by hand (author, time). Planned, cancelled (optional reason, date, author; never reinstated), deleted (archived, leaves the agenda). Edit = correction; reschedule = recorded change with the former slot. | T069-T076 |
| Cancellation reasons | "Patient hospitalized", "Medical contraindication", "Patient's request", "Organizational issue", "Other" (free text required). Before T077: an optional free-text note, read afterwards as "Other" with the note as its text. | T077 |
| Task (patient side) | View of a capture: available = `AVAILABLE`; on-time deadline = control point date; hard deadline = window closing; "Grace period" between the two; completed = `FULFILLED`; closed = `CANCELED`. | T093 |
| Questionnaire session | In progress -> submitted; stale after 24 hours. | T093, T095, T096 |
| Answer status | answered; `skipped` (optional question skipped); `not asked` (hidden by its condition). A blank free text is answered (score 0). | T094, T104 |

## 9. Scores, grades, signals

| Term | Values / rule | Introduced |
|---|---|---|
| Score | Per answer: option score (seed: the option's published number), numeric value, free text 1 when non-blank after trimming else 0, date 1 filled / 0 empty. `skipped` / `not asked` carry a score only when the score rule declares one (seed: 0 on `published-number-score` and `graded-presence-score`). | T104 (catalogue §6) |
| Weighted-sum rule | Per Sensor: weight per question, declared range; total = sum of score x weight. No bands: a sensor score reads as its value. No seeded Sensor carries one. | T103 (T131) |
| Grade | no grade, `NONE`, `NORMAL`, `MODERATE`, `SEVERE`, `EXTREME`, `INFO`; from the score through the grade scale of the score rule (bands, inclusive bounds, no overlap). | T105, T106, T107 |
| Grade display order | EXTREME, SEVERE, MODERATE, NORMAL, then the others (INFO, NONE), wherever a list says highest grade first. | T105 |
| Grade scales (seeded) | `graded-0-4` (0 NONE ... 4 EXTREME), `presence-0-1` (0 NONE, 1 NORMAL), `info-when-present` (0 NONE, 1 INFO). | T062 (catalogue §5) |
| Signal rule | Revisioned; written for a question or for a Sensor / Module; grammar: sources Answer, Collection; attributes score, grade, status; periods current capture, 1 capture ago; operators Is, Is not, Is filled, Is not filled. An association pins a revision. | T108 |
| Seeded signal rules | `graded-appearance` on the 62 graded questions, `free-text-reported` on the 2 "Other symptoms" questions, `graded-threshold` attached to nothing. | T111, T112 |
| Previous answer | Same question in the last capture of the same Module the patient answered (expired and missed captures skipped); UNANSWERED when none or absent. | T111 |
| Signal | Identity, patient, moment, grade, element (question / Sensor / Module), rule, rule revision, answer or Module occurrence. One per triggering question per rule. | T110 |
| Late / missed signal | Module-level signals at the Module's late / missed level; seeded only on Symptom questionnaire A and B: late `MODERATE`, missed `SEVERE`. Missed is raised on an `EXPIRED` capture, never on a `MISSED` one. | T113, T114 |
| Evaluation | Result of evaluating one capture; trigger `late`, `expired` or `fulfilled`; carries its signals. | T113 |
| Emission | Signals emitted together on one answer, NORMAL left out. | T139 |

## 10. Monitoring

| Term | Values / rule | Introduced |
|---|---|---|
| Monitored patient | Patient within the practitioner's visibility with an active program. | T115 |
| Module state (Signals list) | satisfied (`FULFILLED`), awaited (`AVAILABLE`, control point date not passed), late (`AVAILABLE`, date passed; shown like awaited, reads "late" on demand), missed (`EXPIRED` or `MISSED`). | T117 |
| Module state (evaluation list) | awaited, late, missed, satisfied ("Satisfied late" when answered after the due day); upcoming has no entry. | T128 |
| Review status | `NEED_REVIEW` "To review", `FOLLOWING` "Following", `UP_TO_DATE` "Up to date". Only patients with an active program have one; never set = `UP_TO_DATE`. Any -> any by a practitioner (T122: never refused, last gesture wins, a signal emitted after the view loaded is re-raised right after the gesture; from T127: a gesture from a view outdated by a signal or another practitioner's change is refused with an invitation to reload); any -> `NEED_REVIEW` by the platform on a new signal. | T122, T123, T127 |
| Time in status | Counted from the moment the status was set (gesture; evaluation behind a platform change; before T127, a re-raise right after a gesture counts from the re-raise). Minutes, hours, days. Thresholds "watch" / "late": NEED_REVIEW 1 d / 2 d; FOLLOWING 7 d / 14 d; UP_TO_DATE none. | T124 |
| Daily summary | Monday to Friday, 8:00 in each organization's Timezone, one e-mail per practitioner per organization, one block per clinical trial with monitored patients, counts of NEED_REVIEW and FOLLOWING. | T126 |
| Control point name | Occurrence name, else program name; "Anchor" reads "<event> · D+N" or "Program activation". Evaluation entry reads "<state> · <control point name>". | T128 (T130) |
| Note | Text, author named with profession, saved day and time, versions; retraction reasons `PATIENT_ERROR` "Patient error", `DUPLICATE` "Duplicate", `OTHER` "Other" (written reason required); never deleted. | T135, T136, T137 |

## 11. Shared rules

| Rule | Value | Introduced |
|---|---|---|
| Name-matching (folding) | Lower-case; strip accents; map ß->ss, ø->o, æ->ae, œ->oe, ł->l, đ/ð->d, þ->th, ı->i; delete apostrophes; other punctuation -> space; collapse and trim whitespace. Used for duplicate checks and searches. E-mails, phones, national identifiers, IPP and trial identifiers are not folded (fragment match in searches). | T001 |
| Login email canonical form | Trimmed and lower-cased; dots significant. | T012 |
| Phone | E.164 storage, national grouping display; separators ignored; trunk 0 optional; "+" / "00" switches the prefix. | T012 |
| Batches | 25 items per batch appended on scroll, no pagination control, counts are totals. Grouped views: 25 sections per batch, 10 rows per section then "load more". | T004 (T015, T032) |
| Default sorts | Organizations by name; practitioners by last name; patients by birth last name; structures in the association flow by organization then structure name; trials in the association flow by trial then organization name; Signals list by review status then last name (T125). | T004, T011, T016, T033, T043, T125 |
| Dates | dd/mm/yyyy; mm/yyyy for a month of birth; times HH:MM 24-hour. Relative days only in the evaluation list: within 6 days before or after today ("Today", "Yesterday", "Tomorrow", "3 days ago", "In 2 days"), otherwise the date. | T011, T017, T042, T128 |
| First day of the week | Browser locale (Monday for French, Sunday for en-US). | T072 |
| Time zones | Organization timestamps and evaluations: organization Timezone (T002, T128, T129). Activation day and "past day" of an event: patient time zone (T079, T069). Window time of day: Program Template time zone (T085). Daily summary: organization Timezone (T126). | T002 |
| Unsaved changes | Explicit save, no auto-save; leaving asks "Discard changes" / "Keep editing" (organization, structure) or "Discard changes" / "Stay on the page" (practitioner). | T002, T007, T013 |
| Seed keys | Catalogue keys stable between seed runs; a second seed updates in place. | T061 |
| Styling | Colours, tones, icons and struck-through rendering are never specified, only the state they convey. | GUIDE rule 1 |
