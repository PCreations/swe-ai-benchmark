## Bug 1: Registering for an event fails with an internal server error
**Steps to reproduce**
1. Log in at /login/ as `alice` / `qa-password-123`.
2. Open http://indico-qa.test:18090/event/1/registrations/1/ (registration form "Participants" of "Bench Conference 2027").
3. In "Participant list", choose any option, then click "Register".

**Expected**
The registration is created and the confirmation email is sent and logged in the event's "Emails" log. The ticket says existing email logging for events (registration, ...) keeps working.

**Observed**
The registration is not completed. Reloading the registration page shows the form again, as if alice were not registered. An "Unexpected Exception occurred" error email arrives in the mailbox, with the message "name 'event' is not defined". No registration email is delivered to the user.

Not tested: the ticket's main behaviour (embedded images in logged emails, the email-attachment endpoints serving images, the system log "Emails" realm). I couldn't produce a logged email with stored attachments, because registration is the only email flow I could trigger and it crashes. In the invitation page the "Invite" button appeared disabled. For the attachment endpoints I only checked access and missing entries. Using entry 1, attachment 0, which doesn't exist:
- alice got 403 on all four endpoints.
- manager got 404 on the event endpoint and 403 on the category, admin and user endpoints.
- admin got 404 on all four endpoints.
