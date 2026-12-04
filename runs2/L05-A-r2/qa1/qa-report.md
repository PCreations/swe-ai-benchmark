## Bug 1: Registration summary page lists fields that have no data
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In "Bench Conference 2027" > Registration > "Participants" > form setup, add a section with a "single choice" field and a "multiple choice" field (any choices), plus a text field, all optional.
2. Log in as `bob` and register on /event/1/registrations/1/ with only first name, last name and email filled (leave the new fields empty).
3. Open the registration summary page that Bob sees after registering (/event/1/registrations/1/). As `manager`, also open the registrant's details page (/event/1/manage/registration/1/registrations/2/).

**Expected**
The ticket says: "Registration summaries and e-mails only show the fields that have data." Fields without data should not be listed.

**Observed**
The e-mail omits the empty fields, but both summary pages list every field of the section with an empty value (for example "single_choice", "multi_choice", "text", "bool" appear with blank values, and the section appears even when nothing in it was filled).

Everything else I checked behaved as the ticket describes: "Show only if…" in the field dialog, the HTTP 422 refusals (wrong field type, disabled field, manager-only section, self-dependency, cycles, retention conflicts), the HTTP 400 refusals on delete/disable and on section disable/manager-only, live show/hide in the registration form, the "missing data" error for a shown required field, refusal of values for hidden fields, removal of stored data when a field becomes hidden (chained conditions included), and conditions kept on event clone. I did not verify event export/import, cloning of a single registration form, or removal of uploaded files, because I couldn't exercise them through the application.
