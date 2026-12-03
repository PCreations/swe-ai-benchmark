## Bug 1: Invalid or foreign form/tag ids are accepted and silently dropped, so the reminder becomes unrestricted
**Steps to reproduce**
1. Log in as `manager` and open http://indico-qa.test:18090/event/1/manage/reminders/ (this page also gives you the CSRF token).
2. Submit `POST /event/1/manage/reminders/add` with `schedule_type=relative`, a relative offset, `send_to_participants=y`, a sender and a message, plus one of: `forms=<id of a registration form of another event>`, `tags=<id of a registration tag of another event>`, or `forms=abc`. I used a form of another event for the first case, a tag of another event for the second and `abc` for the third.
3. Open the new pending reminder from the Reminders page.
**Expected**
The form should be refused with a validation error ("not a valid choice" or similar). Per the ticket, `forms` takes registration form ids and `tags` takes registration tag ids of this event. A restricted reminder should not be created with a different restriction from the one requested.
**Observed**
Each request returns 200 `{"success":true}` and the reminder is created. Opening it shows no form and no tag selected, so it is an unrestricted "all participants" reminder. A reminder meant for a restricted audience would go to every participant.

## Bug 2: Reminders with form/tag restrictions are not cloned when the event is cloned without its registration forms
**Steps to reproduce**
1. Log in as `manager`. On event 1, open the Reminders page. Reminders restricted to the "Exhibitors" form and/or the tags "Dinner"/"Visa" exist (create one if needed: "Add Reminder", relative to the event, tick Participants, pick a tag, save).
2. Log in as `admin`. On event 1, click Clone, choose "Clone Once" and click Next.
3. In the Contents step leave "Registration forms" unticked and "Reminders" ticked (the default). Click Next, choose the category "Conferences", click Next, then Clone.
4. Open Reminders of the new event.
**Expected**
The ticket only specifies behaviour when forms are cloned too. Reminders are still ticked for cloning, so I expected them to be cloned, for example without the restriction that cannot be mapped.
**Observed**
The new event has no pending reminders at all ("There are no pending reminders."). Reminders restricted by form or tag are dropped without any message. An unrestricted reminder added to event 1 was cloned normally in the same clone. When Registration forms is also ticked, the restricted reminders are cloned correctly, pointing to the new forms and tags.
