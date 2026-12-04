## Bug 1: Submitting protection mode "public" for a menu entry gives a server error
**Steps to reproduce**
1. Log in as `manager` (password `qa-password-123`) and, in "Bench Conference 2027" (event 1), go to Layout > Menu and enable "Customise menu".
2. Send an add-page form submission to `POST /event/1/manage/layout/menu/add?type=page` with `title=T`, `is_enabled=y`, `html=<p>x</p>`, `protection_mode=public`, `acl=[]` and a valid CSRF token. The same request works as a normal form submission with `inheriting` or `protected`.
3. Do the same to edit an existing entry: `POST /event/1/manage/layout/menu/<menu_entry_id>/` with `protection_mode=public`.

**Expected**
Menu entries have no "public" mode (ticket: choices are only "inheriting" and "protected"). The value should be refused as an invalid choice, with a normal form validation error like the other form errors.

**Observed**
HTTP 500 with the message "There was a database error while processing your request. Something went wrong", for both the add and the edit request.
