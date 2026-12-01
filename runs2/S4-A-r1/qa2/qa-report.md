## Bug 1: Former registrant's old registration link still works after an approved transfer
**Steps to reproduce**
1. Log in as `alice`, open http://indico-qa.test:18080/event/1/registrations/1/, register (choose any "Participant list" option). Note the private link shown at the bottom of the summary page (`.../event/1/registrations/1/?token=<T>`).
2. Request a transfer of the seat to first name "Carol", last name "Petit", email `carol@example.org` (an existing Indico account).
3. Log in as `manager`, open the registration's details page in management and click Approve.
4. Log out (or use curl without cookies) and open `http://indico-qa.test:18080/event/1/registrations/1/?token=<T>`, the link Alice had before.
5. Look at the email sent to carol@example.org: its "manage your registration" link is the very same `?token=<T>` link.
6. Send `POST /event/1/registrations/1/transfer?token=<T>` (first_name, last_name, email fields) without being logged in.

**Expected**
"The former registrant can no longer access the registration with their old link." Alice's old link must no longer give access to the registration, and must not allow acting on it.

**Observed**
The old link still opens the registration summary (HTTP 200, "Your registration has been completed", now showing Carol Petit) for anyone holding it, and the POST in step 6 answers `{"success": true}` and records a new transfer request. The recipient's email contains the same link as the old one. The same happened when the recipient was another account holder (admin's registration transferred to alice@example.org). When the recipient had no Indico account (bob → dan@example.org), the email link was different from the one Bob had.

## Bug 2: Several pending transfer requests can exist for one registration, and they survive an approval
**Steps to reproduce**
1. As in Bug 1, register as alice and request a transfer to Carol Petit (carol@example.org).
2. Without any decision, submit a second request for the same registration (via the registration link with `?token=`, POST to `/event/1/registrations/1/transfer`) for "a b", a@b.org. The response is `{"success": true}`.
3. Open the registration in management: two "Seat transfer requested" blocks are shown, each with Approve/Reject. The registrant's summary page shows the "awaiting decision" message twice.
4. Approve the first request (Carol).
5. Reload the registration details page in management.

**Expected**
A registrant has one pending request at a time, or at least a request left over from the former registrant should not stay actionable on a registration that now belongs to someone else (the ticket describes a single pending request per registration; the transfer is "recorded as pending").

**Observed**
The second request is accepted. After the first is approved, the second remains pending and reads "Carol Petit asked on … to transfer this seat to a b (a@b.org)", attributed to the new owner, who sees it on their own summary page as their own pending request, though they never made it.
