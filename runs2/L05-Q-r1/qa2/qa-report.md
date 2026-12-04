## Bug 1: Registration summary shows fields that have no data
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In the "Participants" form of "Bench Conference 2027", add a section with a single choice field "Role" (required, choices Speaker / Participant), and a text field "Talk" (not required) shown only if Role is Speaker.
2. Add an unconditional, non-required text field "Notes" as well.
3. Log in as `alice` and register: choose Role = Participant, leave "Notes" empty, and pick a participant-list visibility option. Submit.
4. Look at the "Summary" on the registration page. Also open the registration as `manager` (Registration > Registrations > the registration) and look at its Summary.
5. Compare with the "Registration confirmation/modified" e-mail in the mailbox for the same registration.

**Expected**
"Registration summaries and e-mails only show the fields that have data" (ticket, last acceptance criterion). Empty fields should not be listed in the summary, as they are not in the e-mail.

**Observed**
The e-mail correctly lists only fields with data. The summary pages (registrant's page and the manager's registration details page) still list empty fields, for example "Affiliation" (empty), "Notes" (empty), and a shown but empty conditional field, as lines with a label and no value.
