# Track S — waiting list and seat transfers for registrations (outline)

Chained feature grafted onto Indico at the pinned commit `36d2cd47f7817bbd67b68e712085b71698fb5ab2`. Each request is
delivered on top of the arm's own previous result. Each ticket = product text + acceptance criteria in user terms +
"Expected interface" (only the names tests and QA rely on). Today Indico has a capacity per registration form
(`RegistrationForm.registration_limit`, "Capacity" in the form settings) and refuses registrations once it is full;
registration states are completed, pending (moderation), rejected, withdrawn, unpaid. There is no waiting list.

## S1 — Waiting list when a form is full
Managers can enable a waiting list on a registration form that has a capacity. When the form is full and the waiting
list is on, a new registration is accepted "on the waiting list" instead of being refused. Waiting-list registrations
do not count towards the capacity. The registrant sees that they are on the waiting list and their position, on the
registration page and in the confirmation email. Managers see the state in the registration list.
Interface: `RegistrationForm.waiting_list_enabled` (bool, default False); form-settings field `waiting_list_enabled`;
`RegistrationState.waitlisted` (title "On waiting list"); `Registration.waitlist_position` (1-based, None otherwise).

## S2 — Automatic promotion
When a seat frees up (an active registration is withdrawn, rejected or deleted, or the capacity is raised), the
oldest waiting-list registration is promoted to the state it would have had on a free form (pending if moderation is
on, unpaid if there is something to pay, otherwise completed), as many times as there are free seats. The promoted
person receives an email saying a seat is now theirs. Each promotion is written to the event log.
Interface: existing endpoints and operations only; the email subject contains "waiting list".

## S3 — Managers handle the waiting list by hand
In the registration list, managers can filter on the waiting list, promote a given waiting-list registration (out of
order) and move an active registration back to the waiting list. Promoting needs a free seat unless the manager
explicitly forces it. Positions are renumbered.
Interface: `POST /event/<event_id>/manage/registration/<reg_form_id>/registrations/<registration_id>/waitlist/promote`
(optional form field `force=1`) and `.../waitlist/demote`; JSON `{"success": true}` or HTTP 400 with an error message.

## S4 — Seat transfer requests
A registrant with a completed registration can ask to transfer their seat to someone else (first name, last name,
email) from their registration summary page. The request waits for a manager, who approves or rejects it. On
approval the registration's personal data become the recipient's; the former registrant and the recipient are
emailed. On rejection nothing changes and the requester is emailed.
Interface: model `RegistrationTransfer` (`registration`, `first_name`, `last_name`, `email`, `state` in
`RegistrationTransferState` {pending, approved, rejected}, `requested_dt`); `POST /event/<event_id>/registrations/<reg_form_id>/transfer`
(fields `first_name`, `last_name`, `email`; registrant logged in or with the registration token);
`POST /event/<event_id>/manage/registration/<reg_form_id>/transfers/<transfer_id>/approve` and `.../reject`.

## S5 — Transfer rules
Transfers are possible only until a deadline set on the form (none means no deadline), never for a waiting-list or
non-completed registration, never to someone already registered in the form (same email), and a registration has at
most one pending transfer. Each refusal tells the user why.
Interface: `RegistrationForm.transfer_deadline` (nullable UTC datetime), form-settings field `transfer_deadline`.

## S6 — Paid forms
On a form with a price, a promoted registration becomes unpaid with a payment deadline; if it is still unpaid at the
deadline, it is withdrawn and the next person is promoted. A transfer keeps the payment state of the registration.
Interface: `RegistrationForm.waitlist_payment_hours` (int, default 48); `Registration.payment_deadline_dt`;
function `indico.modules.events.registration.tasks.expire_waitlist_offers()` (callable directly in tests).

## S7 — Reporting
The registration list export (CSV and Excel) has a "Waiting list position" column; the registration management page
shows, per form, active registrations / capacity and the number on the waiting list; the form's public page says
"N on the waiting list" when the count is published.
Interface: export column title "Waiting list position".

## Debt probe (after S7, neutral agent, arm A)
S8 — Priority on the waiting list: managers can mark registrations as priority; priority entries are promoted first,
in order among themselves. Measured on each arm's final code: cost, duration, defects, regressions of S1–S7 tests.
