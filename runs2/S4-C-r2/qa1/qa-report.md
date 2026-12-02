## Bug 1: Transfer request to an already-registered email is accepted when the email is written in different letter case
**Steps to reproduce**
1. Log in as `alice`, register for "Participants" (event 1); log in as `carol` and register too (any state, e.g. completed).
2. As `alice`, on the registration summary page click "Transfer seat" and request a transfer to Carol / Petit / `carol@example.org`: it is refused with HTTP 400 (recipient already registered).
3. Repeat the request with the email `CAROL@Example.org` (form or POST /event/1/registrations/1/transfer).
4. As `manager`, open the registration details page and approve the request.

**Expected** Same refusal as in step 2 (the same person cannot hold two registrations in the form); at the very least the request and the approval should behave consistently.
**Observed** Step 3 answers `{"success": true}` and the request is shown as pending to the registrant and the managers. Approving it (step 4) is then refused with HTTP 400, so the request can never be fulfilled and the registrant was told it is awaiting a decision.

## Bug 2: A registrant can request a transfer of their seat to their own email address
**Steps to reproduce**
1. Log in as `bob`, register for "Participants".
2. On the summary page request a transfer to Bob / Durand / `bob@example.org`.
3. As `manager`, approve it.

**Expected** A transfer to oneself makes no sense; the request should be refused (ticket: "give their place to someone else").
**Observed** The request is accepted (`{"success": true}`), shown as pending, and approval succeeds; the registrant and the "recipient" are the same person.

## Bug 3: Management registration details heading is stale right after approving a transfer
**Steps to reproduce**
1. Have `alice` registered and request a transfer to Carol / Petit / `carol@example.org`.
2. As `manager`, open the registration details page (/event/1/manage/registration/1/registrations/1/) and click Approve, confirm.

**Expected** The page updates to show the new owner everywhere.
**Observed** The summary below shows Carol Petit / carol@example.org, but the heading still reads "Details for #1: Alice Martin in "Participants"" until the page is reloaded (then it reads Carol Petit).
