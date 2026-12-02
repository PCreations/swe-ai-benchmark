## Bug 1: Registration summary page fails with an error (HTTP 500) when no transfer request exists
**Steps to reproduce**
1. Log in as `alice` (qa-password-123).
2. Open http://indico-qa.test:18080/event/1/registrations/1/, choose any option in "Participant list", click "Register".
3. The registration is created (confirmation email arrives), but the page shown afterwards, and every later visit to /event/1/registrations/1/ as alice, is an error page.
**Expected** A registrant with a completed registration sees their summary page, with the possibility to ask for a transfer of their seat to someone else (first name, last name, email) (ticket, "Requesting a transfer").
**Observed** HTTP 500 on /event/1/registrations/1/ for as long as the registration has no pending transfer request. A server-error notification email is also generated each time. There is no visible way (no form or button) in the UI to request a transfer. Only after sending a POST to /event/1/registrations/1/transfer by hand does the summary page render again (it then shows "A transfer of your registration to Bob Durand (bob@example.org) is awaiting the organizers' decision.").

## Bug 2: Approve and Reject both fail with 404 and nothing happens
**Steps to reproduce**
1. As `alice`, with a registration to event 1, submit a transfer request (POST /event/1/registrations/1/transfer with first_name=Bob, last_name=Durand, email=bob@example.org; returns success true).
2. Log in as `manager`, open /event/1/manage/registration/1/registrations/1/. "Pending transfer requests" lists the request with Approve and Reject buttons.
3. Click "Approve" (or, in another attempt, "Reject"). The same happens with a direct POST to /event/1/manage/registration/1/transfers/1/approve and .../reject, as manager.
**Expected** The transfer is approved (registration becomes Bob Durand / bob@example.org, emails sent to Alice and Bob) or rejected (registration unchanged, Alice emailed); response `"success": true` (acceptance criteria 2 and 3).
**Observed** HTTP 404 "The URL contains invalid data. Please go to the previous page and refresh it." The request stays pending, the registration is unchanged and no email is sent. Approval, rejection, the "already decided is refused" rule (criterion 4) and the manager-only rule for decisions (criterion 5, only 404s were seen for alice/bob) could therefore not be verified at all.
