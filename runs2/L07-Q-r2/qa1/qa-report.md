## Bug 1: Cloning an event with both "Registration forms" and "Reminders" fails with a database error when reminders have form/tag restrictions
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. In "Bench Conference 2027" (event 1), go to Manage > Registration > Registration tags (`/event/1/manage/registration/tags`) and create two tags, "Dinner" and "Visa" (each needs a colour).
2. On Manage > Registration, click "Create form" and create a second form "Exhibitors". Click "Start now" to open it.
3. Go to Manage > Reminders > "Add Reminder". Keep type "Relative to the event start time", set offset 1 week, tick "Participants", tick the form "Exhibitors" under "Filter by forms", select the tags "Dinner" and "Visa" under "Filter by tags", tick "All tags must be present", and save. The reminder is created. Reopening it shows the saved choices.
4. Log out and log in as `admin`. Open Manage for event 1 and click "Clone".
5. Choose "Clone Once" and click Next.
6. On the "What should be cloned?" step, tick "Registration forms". "Reminders" is already ticked by default. Click Next.
7. Choose the category "Conferences" with "Choose category", then "Select". Click Next, then "Clone".

**Expected**
The event is cloned, including its registration forms, tags and reminders. The cloned reminder keeps its form and tag restrictions and points to the cloned forms and tags of the new event (ticket: "When an event is cloned together with its registration forms, its reminders keep their form/tag restrictions, pointing to the cloned forms and tags of the new event").

**Observed**
A "Something went wrong – There was a database error while processing your request" dialog appears. The clone is not created, and the dialog stays on the Clone Event dialog. The error occurs every time I tried it. Cloning with "Registration forms" ticked and "Reminders" unticked works. Cloning with "Reminders" ticked and "Registration forms" unticked also works. Because of this error I could not check that the cloned reminders carry over their restrictions.
