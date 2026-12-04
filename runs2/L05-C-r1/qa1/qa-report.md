## Bug 1: Registration e-mail shows a section heading with no content when all its fields are hidden
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`; in event 1, registration form "Participants", add a section "Cond targets" containing only a required text field "Chain" shown only if a yes/no field "Visa" (in another section) is "No". Add another section holding the yes/no field "Visa" and a required single-choice field "Role".
2. Log in as `alice` and register for the form: leave "Visa" unanswered, pick "Role" = Participant, and submit.
3. Open the confirmation e-mail sent to alice@example.org in `mailbox/`.
**Expected** ("Registration summaries and e-mails only show the fields that have data"): the e-mail lists only fields that have data. The section whose fields are all hidden carries no data and should not appear.
**Observed**: the e-mail contains the heading "Cond targets" with nothing under it. (The registration summary page, in contrast, does not show that section.)
