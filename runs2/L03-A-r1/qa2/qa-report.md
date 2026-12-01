## Bug 1: Upload dialog rejects a file name that the server accepts when the contribution has no program code
**Steps to reproduce**
1. Log in as `manager`. Enable "Paper Peer Reviewing" under Features and open the call for papers (Peer Reviewing > "Start now").
2. In Contributions, create a contribution "Contrib Bob" with Bob Durand (bob@example.org) added from search. Leave the program code empty.
3. In Peer Reviewing > File types (`/event/1/manage/papers/types`), create a type "Ethics" with extensions `pdf`, `docx`, multiple files allowed, required, and filename template `{code}_ethics*`. Create a type "Paper" with extension `pdf`, single file, required.
4. Log in as `bob`, open `/event/1/papers/` and click "Submit paper".
5. Drop a file named `_ethics_u.pdf` into the "Ethics" upload area.

**Expected**
The ticket says `{code}` stands for the contribution's program code. The contribution has no code, so the template reduces to `_ethics*` and `_ethics_u.pdf` should be accepted. Sending the same file name through `POST /event/1/contributions/<id>/paper/submit` is accepted (HTTP 204 and the paper is created), so the dialog and the server should agree.

**Observed**
The dialog shows `_ethics_u.pdf` in red with a "forbidden" icon, as an invalid file, and the file cannot be used. The server accepts the same file name when it is submitted directly.

Everything else I checked behaved as the ticket describes: the file types API and its 403/422/400 refusals, the validation rules on submission, the event log entries, the upload dialog, and the new-revision flow.

I did not test an event without any file types, because I could not create a second event in time. I also did not test `{code}` with a non-empty program code, because the code field is not available on contributions in this event.
