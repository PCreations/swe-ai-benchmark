## Bug 1: Reminder with form/tag filters accepts forms and tags of another event, and then sends to everybody
**Steps to reproduce**
1. Log in as `manager`. In "Bench Conference 2027" (event 1) create registrations in several forms (as in seeded state plus extra forms "Exhibitors"/"Staff" and tags "Dinner"/"Visa"). Make sure a second event exists with its own registration forms and tags (e.g. clone event 1 together with its registration forms; the clone is event 2 with its own form ids/tags ids).
2. In event 1, open Reminders > Add Reminder, choose "Send immediately", tick "Participants".
3. Before saving, submit the form with `forms` = the id of a registration form that belongs to the other event (e.g. 4) and `tags` = the id of a tag of the other event (e.g. 5) (edit the checkbox value / add an option in the browser, or POST to `/event/1/manage/reminders/add`).
4. Save.
**Expected**
The form is refused with a validation error: only the forms and tags of this event may be chosen (the filter must restrict recipients; ticket: "restricted to the participants of chosen registration forms / tags").
**Observed**
The reminder is accepted ("The reminder has been sent.") and was emailed to all active participants of event 1 (4 emails), i.e. as if no restriction existed.

## Bug 2: Reminders carrying form/tag restrictions are not cloned when the event is cloned without its registration forms
**Steps to reproduce**
1. Log in as `admin`. In event 1, have a pending (relative-to-event) reminder with "Participants" ticked and a form and/or tag selected, plus another pending reminder with only an email address and no filter.
2. Clone event 1 (Clone > Clone Once, keep "Reminders" ticked but do NOT tick "Registration forms", category Conferences, start date as proposed) and finish.
3. Open Reminders of the new event.
**Expected**
Both pending reminders are cloned (the ticket only specifies the restrictions are kept when forms are cloned too; "Reminders" was selected for cloning).
**Observed**
Only the unrestricted reminder is present in the new event; the reminder with form/tag restrictions is silently missing.
