## Bug 1: Creating a new field or static text conditional on a checkbox or yes/no field fails with a server error
**Steps to reproduce**
1. Log in as `manager` and open the form setup of "Participants" (event 1, registration form 1).
2. In the "Personal Data" section, create a checkbox field titled "Aid" (no condition). Note its id (call it A).
3. Send `POST /event/1/manage/registration/1/form/sections/1/fields` with `{"fieldData": {"input_type": "text", "title": "Details", "show_if_field_id": A, "show_if_field_values": [true]}}`.
4. Repeat with a yes/no (`bool`) field as the condition field, and with a static text (`POST .../sections/1/text`, `input_type: "static"`) conditional on the checkbox.

**Expected**
The new field (or static text) is created with `showIfFieldId` = A and `showIfFieldValues` = `[true]`, as in the ticket's "Aid for financial aid" example. Invalid conditions only give HTTP 422.

**Observed**
HTTP 500, "There was a database error while processing your request.", and nothing is created. The same happens when the condition field is a checkbox that is itself conditional, or a checkbox in another section. Creating a field conditional on a single-choice or multiple-choice field works. Setting the same condition on an existing field through PATCH also works, so only creation is broken. Because of this, the ticket's "checkbox → required details" scenario cannot be set up in one step when adding the field.

## Bug 2 (minor, may be by design): Conditional yes/no field with no answer is listed with an empty value in the registration summary
**Steps to reproduce**
1. Add a yes/no field "X3" shown only when Role = Speaker.
2. Register as a Speaker and leave "X3" unanswered.
3. Open the registration summary page, and the registration details as manager.

**Expected**
"Registration summaries and e-mails only show the fields that have data" (ticket).

**Observed**
The summary page and the manager's details page list "X3" with an empty value. The e-mail correctly omits it.
