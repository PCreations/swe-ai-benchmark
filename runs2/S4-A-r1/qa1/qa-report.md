## Bug 1: Approving or rejecting a transfer request always fails with 404
**Steps to reproduce**
1. Log in as `alice` (password `qa-password-123`), open http://indico-qa.test:18080/event/1/registrations/1/, register for "Participants" (consent field: "Do not display my participation to anyone").
2. On the summary page click "Request transfer", enter first name Dan, last name Nouveau, email dan@example.org, submit. The summary page shows the request as awaiting the organizers' decision (this part works).
3. Log out, log in as `manager`, open http://indico-qa.test:18080/event/1/manage/registration/1/registrations/1/ (Registration details). The "Seat transfer requested" box shows the request with Approve and Reject buttons.
4. Click "Approve" and confirm with OK (or instead click "Reject" and confirm).

**Expected**
The request is decided (AC 2 and 3): on approval the registration shows the recipient's name and email and the former registrant and recipient are emailed; on rejection the registration is unchanged and the requester is emailed. The endpoints answer `"success": true`.

**Observed**
The POST to `/event/1/manage/registration/1/transfers/<id>/approve` (and `/reject`) returns HTTP 404 ("The URL contains invalid data. Please go to the previous page and refresh it."). The page stays unchanged with the request still pending, and no email arrives in the mailbox. This happens for every pending request I tried (three different registrations, both Approve and Reject), so approval, rejection, the emails, the "already decided is refused" rule (AC 4) and the event-log entries could not be verified at all. The same 404 is returned to non-managers (bob, carol), so the manager-only restriction cannot be told apart either (it should be a 403 for them).

## Bug 2: Invalid transfer request data is refused with HTTP 422 instead of 400
**Steps to reproduce**
1. Log in as `bob` with a completed registration (event 1, form 1) and open the summary page.
2. From the page, POST to `/event/1/registrations/1/transfer` with an empty `first_name` (or empty `last_name`, or `email=notanemail`).

**Expected**
"HTTP 400 with an error message when it is refused" (Expected interface).

**Observed**
HTTP 422 with `{"webargs_errors":{"first_name":["This field cannot be empty."]}}` (similarly for last_name and email "Not a valid email address."). (Refusal for a withdrawn registration does correctly give 400, and the browser form blocks empty fields.)
