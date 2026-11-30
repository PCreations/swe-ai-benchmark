# Seat transfer rules

## Context

Registrants with a completed registration can ask to transfer their seat to someone else (first name, last name,
email) from their registration summary page; managers approve or reject the request from the registration details
page, and on approval the registration takes the recipient's personal data. So far any request is accepted and
queued. Organisers need some rules so that transfers do not create duplicates or last-minute chaos.

## The need

1. **Deadline.** In the registration form settings, managers can set a *transfer deadline* (date and time). After that
   moment, no new transfer request can be made. When no deadline is set, transfers are possible at any time.
2. **Only completed registrations.** A transfer can only be requested for a completed registration: not for a
   registration on the waiting list, pending approval, awaiting payment, withdrawn or rejected.
3. **No duplicates.** A seat cannot be transferred to somebody who is already registered in the same form (same email
   address, ignoring case; withdrawn and rejected registrations do not count). This includes transferring to oneself.
   The same check is made again when a manager approves the request, in case that person registered in the meantime;
   the approval is then refused and the request stays pending.
4. **One at a time.** A registration has at most one pending transfer request. The registrant must wait for the
   decision on the current request before making another one.

Each refusal tells the user why (deadline passed, registration not completed, recipient already registered, a
request is already pending), and no request is recorded. On the summary page the transfer option is only offered when
a request is currently possible; otherwise the reason is shown.

## Acceptance criteria

1. A manager can set and clear the transfer deadline in the form settings; the change appears in the event log.
2. With a deadline in the past, a registrant's transfer request is refused with an explanation; with a deadline in the
   future or no deadline, it is accepted.
3. A registrant on the waiting list, or with a pending or unpaid registration, cannot request a transfer.
4. A request naming the email of someone already registered in the form (in any state other than withdrawn or
   rejected, regardless of upper/lower case) is refused.
5. While a request is pending, a second request for the same registration is refused; once the first one has been
   rejected, a new request can be made.
6. Approving a request whose recipient has registered in the meantime is refused with an explanation and the
   registration is unchanged.

## Expected interface

- `RegistrationForm.transfer_deadline` — nullable UTC datetime; `None` means no deadline.
- Form-settings field `transfer_deadline` (registration form settings page).
- The transfer request endpoint answers HTTP 400 with an error message for each refusal above.
