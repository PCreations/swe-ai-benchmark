# Conditional fields in registration forms

## Context

Event organizers frequently ask for registration form fields that are only displayed when another field has a given
value. Examples:

- a dropdown "Role" with *Speaker* / *Participant*: the fields about the talk are only relevant for speakers;
- a checkbox "Apply for financial aid": only when it is checked should the (required) fields with the details of the
  request be shown;
- a "Do you need a visa?" yes/no field that shows the passport details fields.

Today all fields are always shown, so organizers have to write "only fill this if..." in descriptions and cannot make
such fields required.

## The need

In the registration form setup, a manager can make a field (or a static text) conditional on *one* other field of the
same form, and choose for which values of that field it is shown. The registration form shows/hides the field live
while the user fills it. The server enforces the same logic: a hidden field is never required and never stores data.

## Acceptance criteria

### Form setup (registration managers)

- The configuration dialog of every field and static text has a new option "Show only if…" where the manager selects
  another field of the same registration form and the value(s) of that field for which the current field is shown.
- Fields that can be used as a condition: **checkbox** and **yes/no** (condition: checked/yes or unchecked/no),
  **single choice** and **multiple choice** (condition: any of the selected choices is chosen) and **accommodation**
  (condition: any of the selected accommodation choices is chosen).
- Refused with a validation error:
  - using a field type that cannot be a condition (e.g. a text field), a field from another registration form, a
    disabled field, or a field in a manager-only section;
  - making a field in a manager-only section conditional;
  - making a field depend on itself, or creating cycles (a → b → c → a).
- A field used as a condition for other fields cannot be deleted or disabled, and a section containing such a field
  cannot be disabled or made manager-only; the manager gets an error message explaining why.
- In the form setup, conditional fields are visibly marked, and the fields they depend on are indicated.
- When the data retention period of a conditional field is longer than that of the field it depends on (or vice
  versa for fields depending on it), saving is refused with a message explaining the conflict.
- Conditions are kept when the event or the registration form is cloned, and in event export/import.

### Registering / editing a registration (registrants and managers)

- A conditional field is only shown while its condition field has one of the configured values; conditions can be
  chained (a field depending on a field that is itself hidden is hidden as well).
- While a field is hidden, it is not required: registering without a value succeeds, and no data is stored for it.
- When it is shown, its normal rules apply (e.g. a required field must be filled, otherwise the submission is refused
  with the usual "missing data" validation error for that field).
- Submitting a value for a field that is hidden (according to the submitted/existing data of its condition field) is
  refused with a validation error for that field.
- When an existing registration is modified so that a field becomes hidden, the data previously stored for that field
  is removed from the registration (including uploaded files).
- Registration summaries and e-mails only show the fields that have data.

## Expected interface

- Field configuration (management API, existing endpoints
  `POST /event/<event_id>/manage/registration/<reg_form_id>/form/sections/<section_id>/fields` with
  `{"fieldData": {...}}` and the corresponding `PATCH .../fields/<field_id>`, and the same for static texts
  `.../text`): new keys `show_if_field_id` (id of the condition field, or null) and `show_if_field_values` (list of
  values: `true`/`false` for checkbox and yes/no fields, choice ids for single/multiple choice and accommodation
  fields). Invalid conditions are refused with HTTP 422.
- Deleting (`DELETE .../fields/<field_id>`) or disabling (`POST .../fields/<field_id>/toggle?enable=false`) a field
  used as a condition is refused with HTTP 400.
- The field's view data (`view_data` in the responses and in the form setup data) contains `showIfFieldId` and
  `showIfFieldValues`.
- Model: `RegistrationFormItem.show_if_id` (id of the condition field) and `RegistrationFormItem.show_if_values`
  (list of values), both `None` for an unconditional field.
- Registration submission and modification: existing endpoints
  (`POST /event/<event_id>/registrations/<reg_form_id>/`, `POST .../registrations/<reg_form_id>/edit`), data keyed by
  the fields' HTML names; validation errors are refused with HTTP 422.
