# Seat transfer requests

## Context

For events with limited capacity (registration forms with a capacity, possibly with a waiting list), registrants who
can no longer attend often want to give their place to a colleague instead of simply withdrawing. Today they ask the
organisers by email, who then edit the registration by hand. We want a proper, traceable workflow.

## The need

**Requesting a transfer.** A registrant whose registration is completed can, from their registration summary page
(the page reached through the link in their registration email, or when logged in), ask to transfer their seat to
someone else by giving that person's first name, last name and email address. The request is recorded as *pending*
and the registrant sees on their summary page that a transfer to that person is awaiting the organisers' decision.
Nothing changes in the registration at this point.

**Deciding.** Managers see pending transfer requests on the registration's details page in management (who asked, to
whom, when) and can **approve** or **reject** each one.

- On **approval**, the registration now belongs to the recipient: its first name, last name and email become the
  recipient's (also in the registration's personal data as shown in the registration details), and the registration
  is linked to the recipient's Indico account if one exists with that email (and no longer to the former
  registrant's account). Everything else (state, answers to the other questions, payment) is kept. The former
  registrant can no longer access the registration with their old link. Both are emailed: the former registrant is
  told that their seat has been transferred to the recipient; the recipient is told that a seat at the event has been
  transferred to them, with the link to manage their registration.
- On **rejection**, nothing changes in the registration and the requester is emailed that the transfer was not
  accepted.
- A request that has already been approved or rejected cannot be decided again.

Requests, approvals and rejections are written to the event log.

## Acceptance criteria

1. Logged in as a registrant with a completed registration (or using the link from the registration email), I can
   submit a transfer request with first name, last name and email; all three are required and the email must be
   valid. The request then appears as pending on my summary page.
2. A manager sees the pending request on the registration details page and can approve it: the registration then
   shows the recipient's name and email; the former registrant and the recipient each receive an email about it.
3. A manager can instead reject it: the registration is unchanged and the requester receives an email saying the
   transfer was rejected.
4. Approving or rejecting a request that is no longer pending is refused.
5. Only managers of the event can approve or reject; only the registrant (logged in, or with the registration link)
   can request a transfer of their registration.

## Expected interface

- Model `RegistrationTransfer` (in `indico.modules.events.registration.models.transfers`) with `registration`
  (the `Registration` it concerns), `first_name`, `last_name`, `email`, `state` (a `RegistrationTransferState`) and
  `requested_dt` (UTC datetime of the request).
- `RegistrationTransferState` (same module) with the members `pending`, `approved`, `rejected`.
- `POST /event/<event_id>/registrations/<reg_form_id>/transfer` with form fields `first_name`, `last_name`, `email`:
  the registrant must be logged in, or pass the registration token as the `token` query-string argument (the same
  token as in the link of the registration email). Answers JSON containing `"success": true` when the request is
  recorded, or HTTP 400 with an error message when it is refused.
- `POST /event/<event_id>/manage/registration/<reg_form_id>/transfers/<transfer_id>/approve` and
  `POST /event/<event_id>/manage/registration/<reg_form_id>/transfers/<transfer_id>/reject`: answer JSON containing
  `"success": true`, or HTTP 400 with an error message when the transfer is not pending.
