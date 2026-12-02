## Bug 1: Submitting protection mode "public" for a menu entry gives a database error instead of a validation refusal
**Steps to reproduce**
1. Log in as `manager` (password `qa-password-123`), open http://indico-qa.test:18110/event/1/manage/layout/menu/ and enable "Customise menu".
2. From that page (so the CSRF token is available), send `POST /event/1/manage/layout/menu/add?type=page` with the fields `title=Pub`, `is_enabled=y`, `protection_mode=public`, `acl=[]`, `html=<p>x</p>`.

**Expected**
Menu entries only offer the modes "inheriting" and "protected" (ticket: "no 'public' mode for menu entries"). A value outside these two should be refused with a normal form validation error, the same way other invalid input is, and no entry should be created.

**Observed**
HTTP 500 with the JSON message "There was a database error while processing your request." (title "Something went wrong"). No entry is created.
