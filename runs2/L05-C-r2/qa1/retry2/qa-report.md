## Bug 1: A conditional static text blocks setting a retention period on the field it depends on
**Steps to reproduce**
1. Log in as `manager`, open the form setup of "Participants" (event 1, form 1).
2. Add a section with a checkbox field "Aid" (retention period: none).
3. In the same section add a static text "Note" and set "Show only if…" to "Aid" checked (`POST .../sections/<id>/text` with `input_type: "label"`, `show_if_field_id` = Aid, `show_if_field_values: [true]`).
4. Edit "Aid" and set its retention period to 10 (also try 3).
**Expected**
Saving succeeds. A static text stores no data and has no retention period, so it cannot conflict with the retention of its condition field (ticket: only data retention periods of conditional fields are compared).
**Observed**
HTTP 422: "The retention period of the field "Note", which depends on this field, would be longer than the one of this field". After deleting the static text, the same change is accepted.

## Bug 2: Registration summary shows fields that have no data
**Steps to reproduce**
1. Register (e.g. as `admin`) on "Participants" (event 1) without answering the optional fields "Multi" (multiple choice), "NeedVisa" (yes/no) and "Visa" (yes/no); fill only the required ones.
2. Open the registration page `/event/1/registrations/1/` (summary), and also the registration details in the management area.
**Expected**
"Registration summaries and e-mails only show the fields that have data."
**Observed**
The summary lists "Multi", "NeedVisa" and "Visa" with empty values (the "Acc2" line is shown empty before the accommodation details too). The confirmation e-mail correctly omits them.

## Bug 3: Manager edit of a registration accepts a shown required conditional field left empty
**Steps to reproduce**
1. As `manager`, in form 1 have a required text field "Details" shown only if checkbox "Aid" is checked, "Aid" shown only if yes/no "Visa" is Yes.
2. Take an existing registration (e.g. #6) and submit `POST /event/1/manage/registration/1/registrations/6/edit` with Visa = true, Aid = true, no value for Details (other required data present).
**Expected**
HTTP 422 "Missing data for required field." for Details, because the field is shown and required ("When it is shown, its normal rules apply… registrants and managers").
**Observed**
HTTP 200 and the registration is saved without Details. (The same payload through the public registration endpoint is correctly refused with "Missing data for required field." for Details.)
