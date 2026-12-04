## Bug 1: A regular user (alice) can open the File types page and create, edit and delete file types
**Steps to reproduce** (from the seeded state)
1. Log in at /login/ as `alice` (password `qa-password-123`). She is a regular user, not a paper manager or event manager.
2. Open http://indico-qa.test:18110/event/1/manage/papers/types.
3. While logged in as alice, send `POST /event/1/papers/api/file-types/` with the JSON body `{"name":"Q","extensions":[],"allow_multiple_files":false,"required":false,"publishable":true,"filename_template":null}`. Use a CSRF token taken from any page.
4. Send `PATCH /event/1/papers/api/file-types/<id of the type just created>` with `{"name":"Q2"}`.
5. Send `DELETE /event/1/papers/api/file-types/<same id>`.
6. For comparison, repeat steps 2 and 3 as `bob` and as `carol`.

**Expected**
Only paper managers and event managers can open the management page and create, edit or delete file types. Everyone else is refused with 403 ("Only paper managers (and event managers) can create, edit and delete file types; other users are refused (403)").

**Observed**
- As alice, the File types management page opens (HTTP 200) and lists all file types, with the "Add a new file type" button.
- As alice, the POST returns 200 and creates the file type. The PATCH returns 200 and renames it. The DELETE returns 204 and deletes it.
- Alice also deleted another existing unused file type this way (204).
- Alice's changes are applied to the event.
- As bob and as carol, the management page and the POST are correctly refused with 403.
- So the check works for some regular users but not for alice.
