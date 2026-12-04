## Bug 1: Registration summary shows fields that have no data
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. Open Bench Conference 2027 > Registration > form "Participants" > Configure.
2. Add a section with a yes/no field "Visa" (not required) and a checkbox "Aid". Add a text field "Details" (required) with "Show only if…" set to "Aid" = Checked.
3. Log in as `alice`, open http://indico-qa.test:18100/event/1/registrations/1/ and register, leaving "Visa" unanswered and "Aid" unchecked ("Details" is hidden).
4. Look at the "Summary" shown on the registration page after registering. Also look at the management view of the registration at /event/1/manage/registration/1/registrations/1/.

**Expected**
"Registration summaries and e-mails only show the fields that have data" (ticket, Registering / editing a registration). Fields without data, such as "Visa" and the empty "Affiliation", should not appear in the summary.

**Observed**
The summary lists the empty fields with a blank value: "Affiliation" (blank) and "Visa" (blank). On the manager's view, other empty fields in the form are also listed with blank values. The confirmation e-mail does omit them. Only the summary pages show the empty rows.
