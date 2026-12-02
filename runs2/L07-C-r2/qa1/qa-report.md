## Bug 1: "Filter by forms", "Filter by tags" and "All tags must be present" never appear when "Participants" is checked
**Steps to reproduce** (from the seeded state)
1. Log in as `manager` (password `qa-password-123`).
2. Go to Bench Conference 2027 > Registration. Click "Create form", give it the title "Exhibitors" and create it, so the event has two registration forms.
3. On the Registration page open "Registration tags" > "Configure" and add two tags, "Dinner" (any colour) and "Visa" (any colour).
4. Go to Bench Conference 2027 > Reminders and click "Add Reminder".
5. In the "Recipients" section, tick "Participants". Untick it, then tick it again.

**Expected**
While "Participants" is checked, the dialog shows "Filter by forms" (the event has more than one form), "Filter by tags" and "All tags must be present" (the event has tags). The same applies when editing an existing reminder (ticket: acceptance criteria, first bullet).

**Observed**
The three options never appear in the Add Reminder dialog, however many times "Participants" is toggled. The dialog shows only "Email addresses", "Participants" and "Speakers" under Recipients. The edit dialog of an existing pending reminder behaves the same way, so a manager cannot set or see the form/tag restrictions through the interface.

Everything else I checked behaved as the ticket says. I had to force the hidden fields visible in the browser to test it:
- Saved choices are shown again when the reminder is edited.
- Recipients and sent emails were correct for each filter I tried, and for withdrawn registrants.
- Extra email addresses are not filtered.
- Cloning the event with its registration forms and reminders points the reminders at the cloned forms and tags.
- A regular user gets 403 on the reminders pages.
