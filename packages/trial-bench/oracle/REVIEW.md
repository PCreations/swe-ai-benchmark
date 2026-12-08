# Review of the hidden suite T001-T040

One line per change: ticket, criterion, what, why.

## Scenarios

- T001 AC1: dropped the organizations-list row check; why: the list is T004, the DRAFT status is already read on the detail page.
- T001 AC3: replaced the list count with "the dialog stays open, then succeeds once renamed, landing on the new organization"; why: the list is T004.
- T001 AC4: "nothing is created" now proved by creating the cancelled name afterwards (uniqueness would refuse it); why: the list is T004.
- T002 AC3: new split "complete for activation", judgedFrom T003 (activation enabled with optional fields empty); why: the THEN states it, and it was skipped as not observable.
- T002 AC7: added the "reload" means (prompt, stay, discard; no label check on the browser's own dialog); why: the ticket lists reloading.
- T002 AC7: "another section" moved to its own scenario, judgedFrom T005; why: an organization has no other section before the Structures panel.
- T003 AC4, T010 AC4, T014 AC5: the no-warning check leaves by "back" instead of "another section"; why: no other section exists on those pages at those tickets.
- T005 AC1, AC3: judgedFrom T006; why: structures can only be created through T006.
- T005 AC2: "creation still offered" split off, judgedFrom T006; why: the THEN names the action of T006; the empty message stays judged at T005.
- T008 AC3: new scenario for a SUSPENDED and an ARCHIVED parent (DRAFT structure added after the cascade, exact design wording), judgedFrom T010; why: only DRAFT was covered, and suspending or archiving needs T010.
- T009 AC6: judgedFrom T010; why: the parent is suspended through T010.
- T009 AC1, AC2, AC4, AC7: new scenarios for "practitioners lose / regain access" (area place at a fresh sign-in), judgedFrom T040; why: marked not observable, but T040's "No active affiliation" shows it.
- T010 AC1, AC2, AC3: same "access lost / not regained until the structure is reactivated" scenarios, judgedFrom T040; why: same.
- T011 AC1, AC2, AC4: judgedFrom T012; why: practitioners can only be created through T012.
- T012 AC1: read the result on the practitioners list (T011), and the recorded values on the profile in a split judgedFrom T013; why: the General profile and sidebar are T013.
- T012 AC8: status read on the list; "no billing information" split judgedFrom T013; why: same.
- T012 AC15: "accepted" stays at T012; "stored as +33639987654" split judgedFrom T013; why: the stored number is read on the profile.
- T012 AC10: dropped the step-1 last name read at step 2; no label check for "reload"; why: a step's hidden fields are not on screen (verb doc fixed), and the browser owns the reload dialog's labels.
- T013 AC6: leaves by "another item" (a second practitioner) and checks the navigation proceeds; why: the practitioner has no other section at T013, and the ticket lists another item.
- T014 AC1-AC5: judgedFrom T021; AC8: judgedFrom T020; why: an ACTIVE practitioner needs T020, and "access disabled/enabled" is read by signing in (T021).
- T014 AC6: NOT_INVITED deletion stays at T014; new split judgedFrom T021 deleting ACTIVE, SUSPENDED, ARCHIVED and INVITATION_PENDING practitioners and checking the account is gone; why: "in any status", and only two statuses were covered.
- T015 AC1-AC3, AC5, AC7, AC8: judgedFrom T016; AC6: judgedFrom T019; why: affiliations come from T016, and the menu items "Edit roles" and "Dissociate" from T018 and T019.
- T015 AC4: the empty state is checked for its invitation to associate; dropped the association-action check; why: the THEN states the invitation only, the action is T016's.
- T017 AC8: judgedFrom T020; why: an ACTIVE practitioner needs T020.
- T017 AC10: new scenario on the trial Members rows, judgedFrom T031; why: "any list row showing the status" was not covered.
- T020 AC1: base scenario checks the authenticated hand-over only; "password persisted, consent gate takes over" split judgedFrom T025; why: the consent gate is T025 and signing in is T021.
- T020 AC4: judgedFrom T021; why: signing in with the new email is T021.
- T021 AC1: base scenario checks authentication; "consent gate while pending, the app otherwise" split judgedFrom T025; "Patients view" split judgedFrom T043; why: both screens come from later tickets.
- T021 AC2, AC3, T022, T023, T024: no longer accept the consent (default of `activePractitioner` is now no acceptance; T023/T024 accept it only when asked); why: acceptance is T025, earlier scenarios could not run.
- T022 AC4, T023 AC1-AC3, T024 AC2: "still signed in" reads "not on the sign-in entry" instead of the Patients view; why: the Patients view is T043.
- T025 AC1, AC2, AC3, AC4: reaching the app reads "an app screen past the gate"; Patients view checked in splits AC1 and AC3 judgedFrom T043; AC2, AC3 accept the first consent explicitly; why: the Patients view is T043; AC2 is retired by T060 before T043.
- T026 AC1, AC3: judgedFrom T027; AC2, AC5: judgedFrom T028; why: deploying is T027, activating a deployment is T028.
- T026 AC3: the sections list (General, Members, Programs, Modules) split judgedFrom T078; why: Programs and Modules arrive with T078.
- T026 AC4: "addition still offered" split judgedFrom T027; why: the THEN names the action of T027.
- T030 AC1, AC2, AC3: judgedFrom T031; AC4: judgedFrom T036; AC1 "affiliation actions" split judgedFrom T036; why: members come from T031, the Invite/Edit roles/Dissociate items from T034-T036.
- T030 AC5: dropped the association-action check; why: not in the THEN, and the action is T031's.
- T032 AC8: judgedFrom T036; why: "Edit roles" and "Dissociate" come from T034 and T036.
- T037 AC1: added the ARCHIVED deployment; why: "in any status".
- T040 AC1: not-observable comment made precise (area-scoped content first shows in the Patients view, T043).
- T040 AC7, AC8: also assert no switch is offered while the second area is out of reach; why: with one reachable area the switch lists nothing, so "not among those I can work in" passed vacuously.
- T040 AC9, AC11: the in-app check reads an app screen instead of the Patients view; why: the Patients view is T043.
- T040 AC10: added "affiliated to none" (last affiliation dissociated); why: the GIVEN names both cases.

## Verbs and helpers

- `given.ts` `activePractitioner`: default no consent acceptance, option 'when asked'; added `APP_SCREENS` and `areaPlaceAtSignIn`; why: preconditions buildable at the ticket judged.
- `BatchLoad.allLoaded`: says how completeness is read on screen; why: was undefined for a neutral driver.
- `OrganizationGeneralView.flagged`: reports the required indicators shown, never infers them from empty values; why: the doc hid the rule being tested.
- `confirmStructureCreation`, `continuePractitionerCreation`, `continueAssociation`: also try when disabled; why: "cannot submit" criteria call them on a disabled action.
- `PractitionerRow.fullName`: verbatim, never recomposed; why: the doc stated the order under test.
- `PractitionerCreationStep.values`: only the fields the step shows; why: other steps' values are not on screen.
- `affiliationRowActions`: closes the menu afterwards; why: the next verb otherwise starts from an open menu.
- `AssociationDialogView.selectedCount`: the number the counter states; why: counting checkboxes would include "Already associated" rows.
- `openOrganizationsList`: names the page used before T004 places the action in the list.
- `Practitioner.signIn`, `useApp`, `consentGate`: precise starting state, behaviour on a gate, and document names; why: ambiguous for a driver.

## Kept as not observable (challenged)

- T004 AC3, T011 AC3: an empty platform cannot be built with shared data.
- T017 AC9: a dispatch failure cannot be provoked from outside.
- T022 AC2: response-time consistency has no stated tolerance.
- T002 AC10: no organization timestamp is displayed up to T040.
- T028 AC1 "enrollable", T027 AC1 "nothing open to enrollment": enrollment arrives with T041/T042, whose verbs are not in the DSL yet.
- T039 AC7, AC10: a DRAFT structure without an area only exists in data created before the change.
