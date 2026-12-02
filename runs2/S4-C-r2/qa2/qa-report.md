## Bug 1: A transfer request on a withdrawn registration can still be approved
**Steps to reproduce**
1. Log in as `carol`, register for "Bench Conference 2027" (form "Participants"), then request a seat transfer to Fay Roe, fay@example.org, from the summary page.
2. Log in as `manager`, open Carol's registration details in management, and click "Withdraw" to withdraw the registration. The page still shows "Seat transfer request … Approve / Reject".
3. Click "Approve" on the transfer request (or POST `/event/1/manage/registration/1/transfers/<id>/approve`).

**Expected**
Only a registration that is completed can be handed over (ticket: "A registrant whose registration is completed can … ask to transfer"). Approving a transfer on a withdrawn registration should be refused, or the request should no longer be pending or approvable.

**Observed**
The approval succeeds (HTTP 200). The withdrawn registration is renamed to "Fay Roe" (fay@example.org) and stays withdrawn. The former registrant and the recipient are sent the "transferred" emails.

## Bug 2: Rejection email subject ends with a stray colon and the requester's name
**Steps to reproduce**
1. As `alice`, request a transfer of the seat to Dan Roe, dan@example.org.
2. As `manager`, reject the request from the registration details page.
3. Look at the email sent to alice@example.org in the mailbox.

**Expected**
A clean subject such as "[Indico] Registration transfer rejected for Bench Conference 2027". The approval emails have no such suffix.

**Observed**
The subject is "[Indico] Registration transfer rejected for Bench Conference 2027:" with a trailing colon. In the event log the subject appears as "…Bench Conference 2027: Alice Martin". This is minor and cosmetic.
