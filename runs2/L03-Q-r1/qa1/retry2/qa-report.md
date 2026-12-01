## Bug 1: File type with a multi-part extension ("tar.gz") refuses a matching file
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`. The event "Bench Conference 2027" already has a file type "T4" with allowed extension `tar.gz` (visible at /event/1/manage/papers/types).
2. Create a contribution with yourself as speaker (Manage > Contributions > New contribution > "Add myself").
3. Upload three files to that contribution with `POST /event/1/contributions/<contrib_id>/paper/upload`: `ethics_a.docx`, `main.pdf`, `x.tar.gz`.
4. Submit with `POST /event/1/contributions/<contrib_id>/paper/submit` and body `{"files": {"<Ethics id>": ["<uuid of ethics_a.docx>"], "<Main paper id>": ["<uuid of main.pdf>"], "<T4 id>": ["<uuid of x.tar.gz>"]}}`. The ids are the `id` values from `GET /event/1/papers/api/file-types/` (Ethics=1, Main paper=2, T4=8 in the seeded data).
**Expected**
`x.tar.gz` is accepted for the type T4, whose only allowed extension is `tar.gz`. The paper is created (HTTP 204). Ticket: a file is refused only if its extension is not among the extensions allowed for its file type.
**Observed**
HTTP 422: `File type "T4" does not allow these extensions: gz`. A file whose name ends in `.tar.gz` can never be submitted for T4.

## Bug 2: "Submit paper" button on the contribution page does nothing
**Steps to reproduce** (from the seeded state; file types exist in the seeded data)
1. Log in as `manager` and create a contribution with yourself as speaker (e.g. "N6"; Manage > Contributions > New contribution > "Add myself" > save).
2. Open the contribution's public page, /event/1/contributions/<contrib_id>/ (the "Peer reviewing / Paper" box says "You can submit a paper").
3. Click the "Submit paper" button.
**Expected**
The paper submission dialog opens, with one upload area per file type (ticket: "the paper submission dialog ... shows one upload area per file type").
**Observed**
Nothing happens: no dialog, the URL only gets `#` appended, no request is sent and no error is shown. (The same dialog opens correctly from the "Submit paper" button on /event/1/papers/.)
