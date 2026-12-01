## Bug 1: Cannot upload files when submitting a new revision after "to be corrected"
**Steps to reproduce**
1. As `manager`, enable "Paper Peer Reviewing" for event 1, then on /event/1/manage/papers/ click "Start now" to open the call for papers.
2. As `manager`, create the file types "Paper2" (extension pdf, required) and "ETHICS" (extensions pdf, txt, required) via /event/1/manage/papers/types.
3. Create contribution "Contrib A" with `alice` as a person with submission rights.
4. As `alice`, open /event/1/papers/, click "Submit paper", upload valid files into both areas and submit. The paper is created.
5. As `manager`, open /event/1/papers/1/, choose "To be corrected" in the judgment dropdown and click "Judge".
6. As `alice`, open /event/1/papers/1/ and click "Submit new revision".
7. Drop or choose a valid file (e.g. `_ethics.pdf`) in the ETHICS upload area.

**Expected**
The file uploads, and the new revision can be submitted with one upload area per file type ("when submitting a new revision after 'to be corrected'").

**Observed**
The upload fails right away. The file is shown in red with an "Access Denied – You are not allowed to access this page." error dialog. The browser's `POST /event/1/contributions/1/paper/upload` returns 403. No revision can be submitted through the dialog. (Uploading the same files through the contribution of another paper and posting the uuids to `/event/1/papers/api/1/paper/submit` does work, so only the upload step in the revision dialog is blocked.)

## Bug 2: The `{code}` placeholder disappears from the filename pattern shown in the submission dialog
**Steps to reproduce**
1. As `manager`, create a file type "ETHICS" with filename template `{code}_ethics` and extensions pdf, txt.
2. As `alice` (submitter of a contribution), open /event/1/papers/ and click "Submit paper".

**Expected**
The upload area for ETHICS tells the author the pattern the file name must follow, i.e. `{code}_ethics.*` (or the contribution's code substituted), as defined in the file type.

**Observed**
The hint reads "Filename pattern: _ethics.*": the `{code}` part is missing, so the author cannot tell what the name should start with.
