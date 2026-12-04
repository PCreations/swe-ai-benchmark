## Bug 1: Registering for an event fails with an error and no email is sent
**Steps to reproduce**
1. Log in at /login/ as `alice` / `qa-password-123`.
2. Open http://indico-qa.test:18090/event/1/registrations/1/.
3. Leave the personal data as pre-filled, choose "Do not display my participation to anyone" for "Participant list", and click Register.
**Expected**
The registration is created and the confirmation email is sent and logged in the event log ("Emails" realm). Existing email logging for events (registration, ...) must keep working.
**Observed**
The registration is not created: the form stays displayed and Alice is not listed in the event's registrations. No confirmation email arrives. Instead, an email "Unexpected Exception occurred at localhost: name 'event' is not defined" is sent to support@example.org.

## Bug 2: Sending an event reminder now fails with an error
**Steps to reproduce**
1. Log in as `manager` / `qa-password-123`.
2. Open /event/1/manage/reminders/ and click "Add custom reminder".
3. Choose the "now" schedule type, set recipient `bob@example.org`, subject "QA reminder one", write any message, click Save.
**Expected**
The reminder email is sent to bob@example.org and recorded in the event log "Emails" realm.
**Observed**
An error banner ("Please report this error to us…") appears, no email reaches Bob, and an "Unexpected Exception … name 'event' is not defined" email is sent to support@example.org.

## Bug 3: "Forgot password" fails with an error
**Steps to reproduce**
1. Without being logged in, open /login/ and click "Forgot password".
2. Enter `bob@example.org` and submit.
**Expected**
A password-reset email is sent to Bob (an email that is not tied to any object, so it is not logged). This worked before; nothing in the ticket changes it.
**Observed**
The page /reset-password/ shows "Something went wrong — NameError: name 'event' is not defined". No reset email is sent; the exception email to support@example.org is sent instead.

## Note on coverage
Because every email-sending path I tried crashes, I could not produce a logged email. So I could not check the embedded-image display, the "resend email" dialog, the `content_id` of stored attachments, or the new system-log "Emails" realm. The access checks on the attachment endpoints do behave as asked for the cases I could reach: anonymous users get a redirect to login, a regular user gets 403 on all four logs, and the event manager gets 403 on the category, admin and user logs. A nonexistent attachment gives 404 for the admin and for the event manager on the event log.
