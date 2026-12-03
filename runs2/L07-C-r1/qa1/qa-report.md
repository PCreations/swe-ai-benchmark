## Bug 1: Cloning an event with its registration forms and its reminders fails with a database error
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In "Bench Conference 2027" (event 1), create a second registration form (e.g. "Exhibitors") and a registration tag (e.g. "Dinner", any colour).
2. Go to Organisation > Reminders > Add Reminder. Choose "Relative to the event start time", offset 1 week, tick "Participants". Tick the form "Exhibitors" under "Filter by forms", pick the tag "Dinner" under "Filter by tags", and Save. (The same happens when the reminder is saved with no form or tag filter, and when it has only a form filter.)
3. Log out and log in as `admin`. Open event 1 > Reminders and click "Clone" at the top right.
4. Step 1: choose "Clone Once", then Next.
5. Step 2: tick "Registration forms" (leave "Reminders" ticked; the registration tags option is selected automatically), then Next.
6. Step 3: choose the category "Conferences" (search "Conf", click the result, then "Select"), then Next.
7. Step 4: keep the proposed date and click "Clone".

**Expected**
The event is cloned, with its registration forms, its tags and its reminders. The cloned reminders keep their form/tag restrictions, pointing to the cloned forms and tags of the new event (ticket, last acceptance criterion).

**Observed**
A "Something went wrong – There was a database error while processing your request." dialog appears. The clone is not created and the dialog stays on step 4. It fails every time (3 attempts). Cloning with "Reminders" only (without "Registration forms") works, and so does cloning "Registration forms" only (without "Reminders"). The clone-with-both case could therefore not be used to check that the form/tag restrictions are kept on the cloned reminders.
