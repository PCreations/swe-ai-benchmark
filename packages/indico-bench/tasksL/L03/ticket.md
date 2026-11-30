# File types for paper submissions in peer reviewing

## Context

Conferences using the Peer Reviewing (papers) module often need more than one document from each author. For
example, the IPAC conferences' light peer review must collect, besides the paper itself, an *ethical compliance
statement* requested by the publisher. Today authors can only upload "some files" when submitting a paper; organizers
then have to e-mail every author and track the missing documents by hand.

The Editing module already lets managers define *file types* (name, allowed extensions, single/multiple files,
required, publishable, filename template) and makes submitters upload files per type. Paper managers want the same
for paper submissions.

## The need

Paper managers can define, per event, the file types an author must/can upload with their paper. When at least one
file type is defined, authors upload their files per file type, and the submission is checked against those rules.
When no file type is defined, paper submission keeps working as today (any files, no per-type rules).

## Acceptance criteria

### Managing file types (paper managers)

- In the Peer Reviewing management area there is a new **File types** section (with a "configure" button on the
  peer reviewing overview) where paper managers see the list of file types of the event and can add, edit and delete
  them.
- A file type has: a **name** (required, unique within the event, case-insensitively), a list of allowed
  **extensions** (empty = any extension; extensions are written without a leading dot), whether it **allows multiple
  files**, whether it is **required**, whether it is **publishable**, and an optional **filename template** (a pattern
  without extension where `*` is a wildcard and `{code}` stands for the contribution's program code; it may not
  contain dots).
- Creating a file type with a name already used in the event (ignoring case), a filename template containing a dot, or
  an extension with a leading dot is refused with a validation error.
- Only paper managers (and event managers) can create, edit and delete file types; other users are refused (403).
- A file type that already has files submitted for it cannot be deleted; the manager gets an error message instead.
  The list shows for each file type whether it is already used.
- Creating, editing and deleting file types is recorded in the event log.

### Submitting a paper (authors / users with submission rights)

- When the event has file types, the paper submission dialog (from "My contributions" or the call for papers page,
  and when submitting a new revision after "to be corrected") shows one upload area per file type; the user uploads
  files into each, then submits.
- The submission is refused (validation error, nothing is created) when:
  - a required file type has no file;
  - a file's extension is not among the extensions allowed for its file type;
  - a file type that does not allow multiple files receives more than one file;
  - a file name does not match the file type's filename template;
  - the same file is used in two file types, or two files in the same type have the same name.
- On success the paper (or the new revision) is created with all uploaded files, each file remembering its file type;
  the user is taken to the paper timeline.
- On the paper timeline and in the paper's file lists, only files of **publishable** file types (or files without a
  file type) are considered for the "spotlight" PDF of the revision.
- Events without file types keep the current behaviour: the user can submit any number of files of any kind.

## Expected interface

- File types API (JSON):
  - `GET /event/<event_id>/papers/api/file-types/` → list of file types, each an object with keys `id`, `name`,
    `extensions` (list of strings), `allow_multiple_files`, `required`, `publishable`, `filename_template`
    (string or null), `is_used` (whether files exist for it) and `url`.
  - `POST /event/<event_id>/papers/api/file-types/` (paper managers) with a JSON body using the keys `name`,
    `extensions`, `allow_multiple_files`, `required`, `publishable`, `filename_template` → the created file type
    (same JSON object as in the list).
  - `PATCH /event/<event_id>/papers/api/file-types/<file_type_id>` (paper managers), any subset of those keys → the
    updated file type.
  - `DELETE /event/<event_id>/papers/api/file-types/<file_type_id>` (paper managers) → 204; refused with a 4xx error
    when files already use the file type.
  - Invalid data (e.g. duplicate name) is refused with HTTP 422.
- Management page: `GET /event/<event_id>/manage/papers/types`.
- Paper submission with file types:
  - `POST /event/<event_id>/contributions/<contrib_id>/paper/upload` (multipart, field `file`) uploads one file and
    returns JSON containing its `uuid`;
  - `POST /event/<event_id>/contributions/<contrib_id>/paper/submit` with JSON body
    `{"files": {"<file_type_id>": ["<uuid>", ...], ...}}` creates the paper (initial submission);
  - `POST /event/<event_id>/papers/api/<contrib_id>/paper/submit` with the same body submits a new revision;
  - validation errors are refused with HTTP 422.
- Paper submission without file types: `POST /event/<event_id>/contributions/<contrib_id>/paper/submit-single` and
  `POST /event/<event_id>/papers/api/<contrib_id>/paper/submit-single` with JSON body `{"files": ["<uuid>", ...]}`.
- Model: each paper file has a `file_type` (the file type object, or `None`) — `PaperFile.file_type` /
  `PaperFile.file_type_id`; an event's paper file types are available as `event.paper_file_types`.
