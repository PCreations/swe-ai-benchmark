## Bug 1: Submitting the same uploaded file twice in one file type is accepted
**Steps to reproduce**
1. As `manager`, enable Paper Peer Reviewing on event 1, open the call for papers, and create two file types: "Paper" (extensions `pdf`, single file, required) and "ethics" (extensions `pdf`,`docx`, multiple files allowed, required).
2. Create a contribution with `alice` as speaker (submission rights).
3. Log in as `alice`. Upload `paper.pdf` and `_ethics.pdf` with `POST /event/1/contributions/1/paper/upload` (field `file`); note the returned uuids (P and E).
4. Send `POST /event/1/contributions/1/paper/submit` with JSON `{"files": {"1": ["P"], "2": ["E", "E"]}}` (the same uuid twice in the "ethics" type).

**Expected**
The submission is refused with a validation error (HTTP 422) and nothing is created. The ticket says a submission is refused when "two files in the same type have the same name". Two uploads with the same name in one type are refused (422 "Duplicate filenames found…"), so the same file listed twice should be refused as well.

**Observed**
HTTP 204. The paper is created, and the paper page shows revision #1 with `paper.pdf` and `_ethics.pdf`. The duplicate is accepted without any error.

## Not tested
- The behaviour of an event with no file types (single-file submit and the dialog without per-type areas). The event had file types from the start of my testing and a type with files cannot be deleted, and I could not create a second event.
- Whether `{code}` in a filename template is replaced by a real program code. The test contributions have no code, and `{code}` behaved as empty.
- Access for a paper manager who is not an event manager. I could not assign that role through the UI.

Everything else I checked behaved as the ticket describes:
- File type creation and editing, including the validation errors (HTTP 422) for duplicate names, leading dots and dots in templates.
- Refusal (403) for regular users.
- Refusal of deleting a used type (HTTP 400), and the `is_used` flag.
- The event log entries.
- Submission and new-revision validation, including the refusal of the single-file endpoint when file types exist.
- The submit dialog with one upload area per type.
- The publishable handling on the paper page.
