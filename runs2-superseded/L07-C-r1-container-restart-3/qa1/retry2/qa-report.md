## Bug 1: Reminder form accepts invalid or foreign registration form/tag ids and silently saves an unrestricted reminder
**Steps to reproduce**
1. Log in as `manager`; open http://indico-qa.test:18090/event/1/manage/reminders/ and get a CSRF token from the "Add Reminder" dialog.
2. POST to `/event/1/manage/reminders/add` (XHR) with schedule_type=relative, relative_delta=4, relative_delta_unit=weeks, send_to_participants=y, reply_to_address=manager@example.org, and one of: `forms=999` (nonexistent), `forms=5` (a registration form belonging to another event), `tags=5` (a tag belonging to another event), `tags=abc`.
3. Reopen each created reminder in the list.
**Expected**
Values that are not registration forms / tags of this event should be refused with a validation error ("forms"/"tags" fields of the reminder form in the ticket), and no reminder saved.
**Observed**
Each POST returns 200 `{"success":true}` and a reminder is created. When reopened, no form and no tag is selected, so the reminder is effectively unrestricted and would go to all participants.

(Everything else checked behaved as specified: option visibility, saving and re-display of choices, the recipient rules for forms/tags/all-tags/combined and withdrawn registrants, explicit addresses unaffected, cloning with registration forms, and 403 for a regular user.)
