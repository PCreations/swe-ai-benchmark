## Bug 1: Cloning an event with its registration forms and its reminders fails with a database error
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. Open "Bench Conference 2027" (event 1) > Registration. Create two more registration forms, "Exhibitors" and "Staff".
2. On Registration > Registration tags, create a tag "Dinner" and a tag "Visa".
3. Go to Reminders > "Add Reminder". Choose "Relative to the event start time", offset 1 week. Check "Participants". Under "Filter by forms" tick "Staff". Optionally also pick the tags "Dinner" and "Visa" and tick "All tags must be present". Save.
4. Log out and log in as `admin`. Open event 1 > Clone (top right).
5. Step 1: "Clone once". Step 2: tick "Registration forms" and leave "Reminders" ticked (the default). Step 3: choose the category "Conferences". Step 4: keep the proposed date and click "Clone".

**Expected**
The event is cloned. The cloned event has its own forms and tags, and its reminders keep their form/tag restrictions, pointing to the cloned forms and tags of the new event. The ticket says: "When an event is cloned together with its registration forms, its reminders keep their form/tag restrictions, pointing to the cloned forms and tags of the new event."

**Observed**
A "Something went wrong – There was a database error while processing your request." dialog appears. The clone is not created and the page stays on the old event. The same error occurs when the only pending reminder has just a form restriction (Staff) and no tags.
Cloning works when "Registration forms" is unticked (the reminders are copied, but nothing is restricted). It also works when "Registration forms" is ticked and "Reminders" is unticked. The failure only happens with both ticked, so the restricted reminders can never be cloned together with the forms.
