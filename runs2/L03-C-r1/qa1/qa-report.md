## Bug 1: In the initial paper submission dialog only the first file type's upload area works
**Steps to reproduce** (from the seeded state)
1. Log in as `manager`, enable "Peer Reviewing" for event 1 and start the call for papers.
2. In Peer Reviewing > File types, create at least two file types, e.g. "Ethical" (required, extensions pdf, docx) and "Paper" (required, extension pdf).
3. In Contributions, create a contribution "Paper One" with `alice` as speaker/submitter (the default when adding her from search).
4. Log out, log in as `alice`, open http://indico-qa.test:18080/event/1/papers/ and click "Submit paper" (select the contribution if asked).
5. In the dialog "Submit new paper", click "Choose from your computer" under the first file type ("Ethical") and pick a PDF: it is accepted.
6. Click "Choose from your computer" under the second file type ("Paper"). Then try again by dropping a PDF file onto the "Paper" area.

**Expected**
"The paper submission dialog … shows one upload area per file type; the user uploads files into each, then submits." Every upload area must accept files for its own file type, so that a paper with several required file types can be submitted.

**Observed**
Only the first upload area reacts. Clicking "Choose from your computer" in the second and later areas opens no file chooser. A file dropped onto the "Paper" area is not shown there: it appears in the first area ("Ethical") instead. The "Paper" area stays empty and keeps "This field is required", so a paper with more than one required file type cannot be submitted from this dialog. (The "Upload corrected revision" form on the paper timeline, which has one upload area per file type, does offer a separate file input for each type.)
