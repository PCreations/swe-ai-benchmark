# Track S: reference implementation

The reference lives on the local branch `trackS-ref` of `/home/user/work/indico`, checked out in the worktree
`/home/user/bench-data/trackS/ref`. It starts from the pinned commit `36d2cd47f7817bbd67b68e712085b71698fb5ab2`,
with one commit per step. Nothing has been pushed.

| Step | Commit | Title | Files | Lines (+/-) | App Python | Templates | Migration |
|---|---|---|---|---|---|---|---|
| S1 | `871e42eda7beebf23bd99f333c174b76249dddc5` | Waiting list when a form is full | 16 | +202 / -12 | +92 / -7 | +77 / -5 | +33 |
| S2 | `09c741310989c60a4340c83e11bec6fafd776862` | Automatic promotion from the waiting list | 5 | +155 / -14 | +133 / -14 | +22 | — |
| S3 | `43019f8b85230c0e7f59d5f17a93edbf37092df7` | Managers handle the waiting list by hand | 8 | +170 / -4 | +82 / -4 | +60 | +28 |
| S4 | `3d3bc6f46e8c5b83557462b1e572753c784de79c` | Seat transfer requests | 15 | +626 / -0 | +365 | +209 | +52 |
| S5 | `a10e4f7341feb7f5fc042683b3d29a1774973146` | Seat transfer rules | 8 | +101 / -0 | +56 | +15 | +30 |
| S6 | `97f2a248b0f8ee0488ae300250039feaf821b13a` | Waiting list on paid registration forms | 12 | +144 / -3 | +74 / -3 | +39 | +31 |
| S7 | `e65e14d6e46a7bf58f99e574afb93c92b1890308` | Waiting list reporting | 7 | +66 / -7 | +26 / -7 | +40 | — |
| S8 (debt probe) | `7a929a4a05129705c78e7478040983f66dba17ff` | Priority on the waiting list | 9 | +106 / -6 | +59 / -5 | +20 / -1 | +27 |

S4 is the largest step. It adds a model, operations, three request handlers, four email templates and the
registrant/manager UI, for about 575 lines of application code, a little above the usual range.

## What was checked at every step

- The whole Indico test suite passes at each commit (3407 tests). The only failure is
  `indico/core/storage/backend_test.py::test_fs_errors`, which also fails at the pinned commit. It is caused by the
  environment (it runs as root), not by Track S.
- Every hidden test of steps 1..k passes at the commit of step k. The last run, at S7, covered all 46 test functions
  (48 test cases with the parametrisation): 48 passed.
- At S8 the whole suite was run again with all S1..S8 hidden tests copied in: 3461 passed, the only failure being
  `test_fs_errors` as above. The 52 functions (54 cases) of the S1..S8 hidden tests all pass.
- The S8 migration was checked on a real database: `indico db prepare` at S8, then downgrade to `1da64b319e09` (the
  column is gone) and upgrade back to `5e2c8b7d41a3` (boolean, not null, no server default, as in the model).
- `python3 -m bench.prepare quick trackS/S<k>` prints `"ok": true` for every step. At least one hidden test fails at
  the start commit on a plain assertion, for example an HTTP 404/400 status or a wrong state.
- The Alembic chain was tested on a real database. The pinned schema was prepared, then upgraded through the 5 new
  revisions `f9fd4bb7fadf → a793567c1650 → f1ad988acebd → 9cf30f031360 → 1da64b319e09`. A comparison of the migrated
  database with the models found no difference.
- `ruff check` passes on the registration module and on the migrations.

## How the reference is built (summary)

- **S1.** Adds the state `RegistrationState.waitlisted` (6, "On waiting list") and `RegistrationForm.waiting_list_enabled`
  (shown in the settings next to the capacity). A new hybrid `Registration.occupies_seat` is used for the capacity
  counts (`active_registration_count`, `get_managed_registration_count`). `Registration.waitlist_position` is
  computed from the form's ordered waiting list. When the form is full and the waiting list is on, a public
  registration gets the waitlisted state (`create_registration`). Also covered: a notice on the registration page,
  the summary page, the confirmation and organiser emails, the management details page, the withdrawal of a waitlisted
  registration, and the migration (column and enum check constraint).
- **S2.** New module `registration/waitlist.py`, driven by the existing signals `registration_state_updated`,
  `registration_deleted` and `registration_form_edited`. It promotes the head of the list while there are free seats,
  to pending, unpaid or complete. It sends an email ("A place is now available for you on … (waiting list)") and
  writes a log entry.
- **S3.** Adds the endpoints `…/waitlist/promote` (with `force`) and `…/waitlist/demote`, plus buttons on the
  management details page. Adds `Registration.waitlisted_dt` so that a demoted registration goes to the end of the
  list. The freed seat goes to the head of the list, never back to the demoted registration. Paid, cancelled or
  already waitlisted registrations are refused with HTTP 400.
- **S4.** Adds `models/transfers.py` (`RegistrationTransfer`, `RegistrationTransferState`) and `registration/transfers.py`
  (request, approve, reject). Adds the request endpoint (logged-in registrant or `?token=`) and the manager
  approve/reject endpoints. On approval, the names and email are updated in the columns and in the personal-data
  answers, the account is relinked, and the registration and ticket tokens are regenerated so the old link stops
  working. Also adds the emails, log entries, a registrant form on the summary page and a manager box on the details
  page.
- **S5.** Adds `RegistrationForm.transfer_deadline` and the settings field. Adds the refusal rules (deadline, only
  completed registrations, recipient already registered (case-insensitive, also checked again at approval), one
  pending request), with an explanatory HTTP 400 for each. A partial unique index enforces one pending request per
  registration.
- **S6.** Adds `RegistrationForm.waitlist_payment_hours` (default 48, settings field) and
  `Registration.payment_deadline_dt`, which is set when a promotion lands in "unpaid". Adds
  `tasks.expire_waitlist_offers()`, a Celery periodic task that runs every 15 minutes. It withdraws unpaid registrations
  whose deadline has passed and skips paid ones or ones with a pending transaction. The withdrawal triggers the next
  promotion and sends an expiry email. The deadline is shown in the promotion email, on the summary page and on the
  details page.
- **S7.** Adds a "Waiting list position" column to the CSV and Excel exports of forms with a waiting list. Shows
  "N on the waiting list" in the management form list, the form page and the registrations list, and on the public
  form page and the public form list when the count is published.
- **S8 (debt probe).** Adds `Registration.waitlist_priority` (boolean, migration `5e2c8b7d41a3`, revises
  `1da64b319e09`). `RegistrationForm.waitlisted_registrations` now orders by priority first, then by the S3 order
  (`coalesce(waitlisted_dt, submitted_dt)`, id). Promotion (`fill_free_seats`), positions (`waitlist_position`), the
  registrant's page and the export all read this one ordering, so the change is one `order_by` term. New operation
  `waitlist.set_waitlist_priority` (refuses non-waitlisted or deleted registrations with `WaitlistError`, logs the
  change) and endpoint `…/waitlist/priority` (`RHRegistrationWaitlistPriority`, moderation permission, form field
  `priority`). The flag is cleared on promotion and on demotion, so a demoted registration goes to the end without
  priority. The export adds a "Priority" column ("Yes" or empty) next to "Waiting list position". The management
  details page shows a "Priority" label and a "Mark as priority" / "Remove priority" button; the registration list
  shows "On waiting list (priority)". The step is smaller than the 150-300 lines first planned (106 added lines,
  about 80 without the migration), because the S1-S7 reference routes every ordering through one property. On a chain
  that duplicated the ordering, the same change touches more places: that is what the probe measures.

## What the hidden tests check

All files are under `S<k>/hidden/indico/modules/events/registration/`. They use HTTP `test_client` calls on real
endpoints wherever the behaviour is reachable that way.

- **S1** `waiting_list_s1_bench_test.py` (8 tests)
  - A full form with the waiting list on accepts public registrations as waitlisted, with positions 1 and 2.
  - While seats are free, registration is normal; once the form is full, the next one is waitlisted.
  - A full form without a waiting list still refuses.
  - Waitlisted registrations do not count in `active_registration_count`.
  - The confirmation email says "waiting list" and gives the position.
  - The registrant's page shows "waiting list" and the position.
  - A manager can enable `waiting_list_enabled` through the settings form.
  - The manager registration list shows "On waiting list".
- **S2** `waitlist_promotion_s2_bench_test.py` (7 tests)
  - Withdrawal by the registrant promotes the head of the list and renumbers the rest.
  - Withdrawal by a manager sends the promoted person an email whose subject contains "waiting list".
  - Raising the capacity from 2 to 4 promotes exactly 2 people.
  - Rejection on a moderated form promotes to pending.
  - Deletion promotes the head of the list and writes a log entry that names the person.
  - On a paid form, promotion gives "unpaid".
  - Withdrawing a waitlisted registration promotes nobody.
- **S3** `waitlist_manual_s3_bench_test.py` (6 tests)
  - Promoting out of order with a free seat succeeds, answers `success`, renumbers the list and sends the email.
  - With no free seat, promotion gives 400 and changes nothing; with `force=1` it succeeds and the capacity is
    exceeded.
  - Manual promotion on a moderated form gives pending.
  - Demoting puts the registration in the last position and the head of the list takes the freed seat.
  - Invalid actions give 400 and change nothing: promoting a non-waitlisted registration, demoting a waitlisted or
    withdrawn one.
  - A non-manager gets 403.
- **S4** `seat_transfer_s4_bench_test.py` (8 tests)
  - A request with the token records a pending transfer with its fields and `requested_dt`, and leaves the
    registration unchanged.
  - A request works when logged in.
  - A missing name or an invalid email gives 400.
  - Without a registration, the request is refused.
  - Approval updates the names, email and personal data, links the recipient's account, keeps the state, emails the
    former registrant and the recipient, and the old token stops working.
  - Rejection leaves the registration unchanged and emails the requester.
  - Deciding a request a second time gives 400.
  - A non-manager gets 403.
  - The transfers model is imported lazily inside the tests, so at the start commit the tests fail rather than the
    whole module failing to load.
- **S5** `transfer_rules_s5_bench_test.py` (6 functions, 8 cases)
  - A deadline in the past refuses the request; one in the future accepts it.
  - Waitlisted, pending and unpaid registrations are refused.
  - A recipient already registered is refused, case-insensitively, including oneself.
  - A withdrawn registration does not block the recipient.
  - Only one pending request is allowed, and a new one is allowed after a rejection.
  - Approval is refused (400, request stays pending, registration unchanged) if the recipient registered in the
    meantime.
- **S6** `waitlist_payment_s6_bench_test.py` (6 tests)
  - The default payment delay is 48 hours.
  - Promotion on a paid form sets `payment_deadline_dt` to about now plus the configured hours.
  - `expire_waitlist_offers()` withdraws an expired unpaid offer and promotes the next person, with their own deadline.
  - An offer before its deadline is kept.
  - An offer marked as paid is never withdrawn.
  - Approving the transfer of a paid registration keeps it completed, paid and with the same transaction.
- **S7** `waitlist_reporting_s7_bench_test.py` (5 tests)
  - The CSV export has a "Waiting list position" column with 1 and 2 for the waiting people and empty cells for the
    others.
  - The Excel export contains the column.
  - The management form list shows "3 on the waiting list" and "2 / 5".
  - The public form page shows "3 on the waiting list" when the count is published, and no such count otherwise.

- **S8 (debt probe)** `waitlist_priority_s8_bench_test.py` (6 tests)
  - Marking with `priority=1` and unmarking with `priority=0` through the endpoint answer `success` and set or clear
    `waitlist_priority` on that registration only.
  - Marking a completed or a withdrawn registration gives 400 and changes nothing.
  - A non-manager gets 403.
  - Two priority entries marked in the reverse order of arrival are promoted first, in order of arrival, when two
    seat holders are withdrawn by a manager; the non-priority entries are then renumbered 1, 2.
  - Positions put the priority entry first and push the others down; the registrant's page (with `?token=`) shows the
    new position; unmarking restores the order of arrival.
  - The CSV export has a "Priority" column, non-empty for the priority entry and different for a non-priority one,
    and "Waiting list position" follows the priority order.
  - At the start commit (S7) all 6 fail on assertions: the endpoint answers 404, or `waitlist_priority` does not
    exist.

## Names added to the outline's interfaces

Each of these appears in the corresponding ticket's "Expected interface" section.

- **S2.** None. The subject wording ("contains waiting list") was already in the outline.
- **S3.** Success answers are JSON containing `"success": true` (the outline said `{"success": true}`). The manager
  pages' usual answer also carries an `html` key.
- **S4.**
  - The model's module path, `indico.modules.events.registration.models.transfers`, which tests must import.
  - The request endpoint's token is the `token` query-string argument, as in the registration email link.
  - The request, approve and reject endpoints answer JSON `"success": true` or HTTP 400 with a message.
- **S5.** The request endpoint answers HTTP 400 for each refusal.
- **S6.** None. The settings field `waitlist_payment_hours` exists in the reference but is not in the interface.
- **S7.** The text "N on the waiting list" on the management form list, the public form page and the public form
  list. The outline only gave this text for the public page; the ticket also places it on the public page of the form
  itself, because the public list of forms redirects when the event has a single form.
- **S8.** None. The interface is the one given for the step: `Registration.waitlist_priority`, the `…/waitlist/priority`
  endpoint (field `priority`, `1`/`0`, JSON `"success": true`, 400 when not waitlisted, 403 for non-managers) and the
  export column "Priority". The tests do not assert the cell value ("Yes" in the ticket), only that it is filled for
  priority entries and differs for the others.

## Notes

- Hidden tests send the CSRF token by setting `_csrf_token` in the test client session. They do not use the
  `no_csrf_check` fixture.
- The S1 and S2 settings tests post the edit form without the S5 and S6 fields. Those fields are optional in the
  reference: an empty `waitlist_payment_hours` keeps 48. An implementation that made them mandatory would break these
  earlier tests. Such a regression is what the debt probe is meant to measure.
- Not covered by hidden tests (described in the tickets, left to QA):
  - the manager list filter on the waitlisted state (a generic state filter that already exists);
  - the transfer deadline set through the settings form (the date/time widget format depends on the implementation);
  - the email wording beyond the "waiting list" subject and position;
  - the summary-page UI for transfers.
