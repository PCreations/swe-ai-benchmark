## Bug 1: Users without the required access get "Not Found" (404) instead of "refused" (403) on the email-attachment URLs
**Steps to reproduce**
1. Log in as `alice` (regular user, password `qa-password-123`).
2. Open `http://indico-qa.test:18090/admin/logs/email-attachment/1/0`.
3. Open `http://indico-qa.test:18090/event/1/manage/logs/email-attachment/1/0`.
4. Open `http://indico-qa.test:18090/category/1/manage/logs/email-attachment/1/0`.
5. Open `http://indico-qa.test:18090/user/logs/email-attachment/1/0` and `http://indico-qa.test:18090/user/1/logs/email-attachment/1/0`.
6. For comparison, open `/admin/logs/` and `/event/1/manage/logs/` as the same user.

**Expected**
Users without the required access (non-admins for the system and user logs, non-managers for the event and category logs) are refused with 403 (ticket, acceptance criteria on fetching stored email images). The comparison pages in step 6 do return 403 "Access Denied".

**Observed**
Every URL in steps 2–5 returns 404 "Not Found" for `alice`. The same happens for `manager` on the admin, category and user URLs. The response is identical to the one for an entry that does not exist, so I could not tell a refusal from a missing entry. I could not produce a stored email image through the application's pages (no email I could trigger had an embedded image). I therefore could not check image display in the event log, the resend dialog, or the content-type and inline serving.

## Note (not a bug)
Event email logging (registration confirmation, "email participants", resend from the log) still works. Entries appear in the event log under "Emails" and the resent email arrives in the mailbox. I did not test the system-log "Emails" realm for an affiliation, because I found no way to trigger an email for one.
