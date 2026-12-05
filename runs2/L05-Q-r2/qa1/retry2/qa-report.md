## Bug 1: Registration summary page shows fields that have no data
**Steps to reproduce**
1. Log in as `manager`. Create a new registration form in event 1 (Registration > Create form), open it ("Start now"), and in its form setup add a section with a single-choice field "Role" (choices Speaker / Participant, not required).
2. Log in as `alice` and register in that form without choosing a Role.
3. Open the registration page of that form (`/event/1/registrations/<form id>/`) and look at the Summary. Managers see the same on `/event/1/manage/registration/<form id>/registrations/<registration id>/`.

**Expected**
"Registration summaries and e-mails only show the fields that have data" (ticket, "Registering / editing a registration").

**Observed**
The e-mail "Registration for Bench Conference 2027" correctly omits "Role". The Summary page lists a "Role" row with an empty value, next to the rows that have data. Hidden conditional fields are correctly omitted from the summary, but other fields with no data still appear.

## Bug 2: A value submitted for a hidden checkbox is accepted
**Steps to reproduce**
1. In a registration form, create a single-choice field "Role" (Speaker / Participant), a required text field "Talk" shown only if Role is Speaker, and a checkbox "Aid" shown only if Role is Participant.
2. As a registrant, POST to `/event/1/registrations/<form id>/` with Role = Speaker, Talk = "t", and `field_<Aid id>: false`. Alternatively edit an existing registration as `manager` with the same data at `.../manage/registration/<form id>/registrations/<id>/edit`.

**Expected**
"Submitting a value for a field that is hidden (according to the submitted/existing data of its condition field) is refused with a validation error for that field" (HTTP 422).

**Observed**
HTTP 200 and the registration is saved (nothing is stored for Aid). The same request with `field_<Aid id>: true` is correctly refused with 422 "This field is not available with the current answers.", and so is a hidden text field with a value. Only the hidden checkbox with `false` is accepted.

Not tested: event export/import, because no way to do it through the application's pages was found.
