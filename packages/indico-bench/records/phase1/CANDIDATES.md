# Phase 1 record: candidates in draw order (seed 20261130)

| Type | PR | Outcome | Reason |
| --- | --- | --- | --- |
| multi-module feature | #7177 | task T01 |  |
| multi-module feature | #7256 | rejected | interface not specified by the ticket: the feature (favourite contributions) is only observable through names the PR invents (User.favorite_contributions relationship, favorite_contribution_table, /api/contributions/favo |
| multi-module feature | #6560 | rejected | interface not specified by the ticket: the email preview is only reachable through the PR-invented endpoint event_registration.notification_preview (/manage/registration/<id>/notification-preview, POST with 'message'/'st |
| multi-module feature | #7504 | rejected | interface not specified by the ticket: QR code generation is only observable via the PR-invented endpoints events.url_qr_code_metadata (/qr/info) and events.url_qr_code_image (/qr/image), their query params (url, size_na |
| multi-module feature | #7885 | task T02 |  |
| multi-module feature | #6104 | rejected | interface not specified by the ticket: hiding academic titles is only switchable through the PR-invented event setting persons_settings 'show_titles' / Event.show_titles and the new ManagePersonListsForm field show_title |
| multi-module feature | #7251 | rejected | interface not specified by the ticket: the ticket only suggests a config key as an example ('eg. ENABLE_GRAVATAR'), while the reference implements a different, inverted key DISABLE_GRAVATAR. A test using ENABLE_GRAVATAR  |
| multi-module feature | #6909 | rejected | interface not specified by the ticket: the main behaviour (resending an email from an event log entry) is only reachable through the PR-invented endpoint logs.resend_email (/event/<id>/manage/logs/api/resend-email/<log_e |
| symptom-only bug | #7240 | task T03 |  |
| symptom-only bug | #6769 | task T04 |  |
| symptom-only bug | #7668 | task T05 |  |
| symptom-only bug | #6929 | task T06 |  |
| symptom-only bug | #6542 | task T07 |  |
| symptom-only bug | #7245 | rejected | interface not specified by the ticket: the bug (deselecting every 'What to clone' item, e.g. the only 'Speaker' option of a lecture, makes CloneContentsForm fall back to the default selection because an empty checkbox li |
| symptom-only bug | #6534 | task T08 |  |
| symptom-only bug | #6658 | task T09 |  |
| symptom-only bug | #7698 | accepted, reserve |  |
| symptom-only bug | #7205 | accepted, reserve |  |
| symptom-only bug | #6494 | not examined (target reached) | |
| symptom-only bug | #6541 | not examined (target reached) | |
| symptom-only bug | #7174 | not examined (target reached) | |
| symptom-only bug | #6417 | not examined (target reached) | |
| symptom-only bug | #7548 | not examined (target reached) | |
| symptom-only bug | #6936 | not examined (target reached) | |
| symptom-only bug | #6559 | not examined (target reached) | |
| changed rule | #6754 | task T10 |  |
| changed rule | #6918 | rejected | interface not specified by the ticket: selecting a subset of invitees is only observable through the reminders API (send/metadata/preview) via a request parameter the PR invents ('invitation_ids', plus metadata endpoint  |
| changed rule | #6186 | rejected | interface not specified by the ticket: the distinction is only observable through the PR-invented enum member EditableState.accepted_submitter (value 7, title 'Accepted by Submitter'); the ticket explicitly allows other  |
| changed rule | #6846 | task T11 |  |
| changed rule | #6567 | task T12 |  |
| changed rule | #6660 | task T13 |  |
| changed rule | #7433 | task T14 |  |
| changed rule | #7187 | rejected | interface not specified by the ticket: the behaviour (no 'to be corrected' after N-1 judgments) can only be triggered by configuring the new limit, whose setting/form field names (limit_review_cycles, max_review_cycles i |
| small local task | #7782 | task T15 |  |
| small local task | #7569 | rejected | interface not specified by the ticket: the ticket asks for a {contribution_link} placeholder in 'abstract email notifications', which in Indico are the abstract notification templates (abstracts/placeholders.py, context  |
| small local task | #7100 | rejected | interface not specified by the ticket (and behaviour ambiguous): the only server-side observable is the 'action' value posted to the existing bulk endpoint editing.api_apply_judgment; the reference accepts a new value 'r |
| small local task | #6608 | rejected | interface not specified by the ticket: the flat layout is only reachable through a new query argument 'flat' on the existing registrations_attachments_export endpoint (exposed by a new action-menu entry), a name the PR i |
| small local task | #7551 | task T16 |  |
| small local task | #7134 | rejected | interface not specified by the ticket: the only way to observe tag editing is the PATCH payload of RHReviewEditable, whose shape the PR redesigns (start key 'text' replaced by 'comment', new optional 'tags', text no long |
| small local task | #6784 | rejected | interface not specified by the ticket: the bulk reset is only reachable through a new endpoint (URL /manage/registration/<id>/registrations/reset, endpoint registrations_reset, RHRegistrationsReset) invented by the PR; t |
| small local task | #7536 | rejected | interface not specified by the ticket: section cloning is only triggerable through the PR's new use of a 'clone' query argument on the add-section endpoint (RHAddSurveySection, section_to_clone). The ticket does not say  |
| small local task | #6964 | task T17 |  |
| small local task | #6732 | task T18 |  |
| small local task | #6972 | rejected | interface not specified by the ticket: the new invitation option is only observable through PR-invented names (RegistrationInvitation.lock_email column, InvitationFormBase.lock_email form field, create_invitation(lock_em |
| small local task | #6822 | rejected | interface not specified by the ticket: copying a regform is only observable through PR-invented names (new endpoint event_registration.clone_regform at /manage/registration/<id>/clone, RHRegistrationFormClone, Registrati |
