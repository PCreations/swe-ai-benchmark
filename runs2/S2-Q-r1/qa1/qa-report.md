## Bug 1: A person invited with "skip moderation" cannot join the waiting list of a full form
**Steps to reproduce**
1. Log in as `manager`. Open the settings of form "Participants" (/event/1/manage/registration/1/edit): enable "Limit registrations" with a limit of 2 and the waiting list; Save.
2. On Registration > Invitations, click Invite > New user, give first name "Inv", last name "Two", email inv2@example.org, tick "Skip moderation", set a subject, and send the invitation (this works while the form is not full).
3. Fill the two places (for example two guests registering through /event/1/registrations/1/, or two accounts). The form is now full.
4. Open the invitation link from the invitation email (mailbox) in a logged-out browser and click "Register".
**Expected**
The registration is accepted "On waiting list" like any other registrant of a full form. When a place frees up, this person is promoted and, because of "skip moderation", does not become "pending" (ticket: "pending if the form is moderated (unless the person was invited with 'skip moderation')").
**Observed**
Nothing is registered. The page stays on the invitation form and shows the message "You cannot register for this event". The invited person cannot be on the waiting list, so the "skip moderation" promotion case cannot be reached.

## Bug 2: The Invitations page is blank when the form is full
**Steps to reproduce**
1. Log in as `manager`. In the form settings, set "Limit registrations" to 5 (or any limit) and fill all the places with registrations (a waiting list is not needed).
2. Open Registration > Invitations (/event/1/manage/registration/1/invitations/).
**Expected**
The Invitations page is displayed (the "Invite people" and "Remind pending invitees" blocks), as when the form is not full.
**Observed**
Only the title `Invitations for "Participants"` is shown, with an empty body. No Invite button is available. The page displays normally again once the limit is removed or raised so that the form is no longer full.
