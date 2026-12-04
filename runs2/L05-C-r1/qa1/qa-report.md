## Bug 1: Registration summary still lists fields that have no data
**Steps to reproduce**
1. Log in as `manager`. Open the registration form setup of "Participants" (event 1, form 1).
2. Add a section "Sec A" with a text field "Txt" (not required), a yes/no field "Visa" (not required) and a multiple choice field "Days" (not required).
3. Log in as `alice` and open http://indico-qa.test:18100/event/1/registrations/1/. Fill the required fields, leave "Txt", "Visa" and "Days" empty, and register.
4. Look at the "Summary" block on the page shown after registering. Then open the same registration as `manager` (Registration > Participants > the registration's details page).

**Expected**
"Registration summaries and e-mails only show the fields that have data." Txt, Visa and Days should not appear in the summary.

**Observed**
The summary lists "Txt", "Visa" and "Days" with empty values, both in the registrant's view and in the manager's details page. The confirmation e-mail does leave them out, so the web summary and the e-mail are inconsistent.

## Bug 2: Sections whose fields are all hidden/empty are still shown (form and e-mail)
**Steps to reproduce**
1. As `manager`, in form "Participants", add a section "Sec B" containing only fields that depend on a field of another section (for example a required text "Talk" shown only if single-choice "Role" is "Speaker").
2. As `bob`, open the registration page and select "Participant" as the role.
3. Look at the form. Then submit the registration and read the confirmation e-mail sent to bob@example.org.

**Expected**
All fields of the section are hidden or have no data, so the section has nothing to show. The ticket asks for summaries and e-mails to show only fields that have data.

**Observed**
The form shows the "Sec B" header with an empty body. The e-mail contains a "Sec B" heading with no fields under it.
