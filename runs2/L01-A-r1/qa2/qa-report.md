## Bug 1: Submitting protection mode "public" for a menu entry gives a server error (HTTP 500)
**Steps to reproduce**
1. Log in as `manager`. Open http://indico-qa.test:18110/event/1/manage/layout/menu/ and enable "Customise menu".
2. Add a custom page (title "P", any content) so that it exists, and note its menu entry id.
3. Submit the edit form `POST /event/1/manage/layout/menu/<menu_entry_id>/` with a valid CSRF token and the fields `title=P`, `is_enabled=y`, `protection_mode=public`, `acl=[]`, `html=x`.
   (The form only offers "Inheriting" and "Protected", so this value has to be sent by hand.)

**Expected**
"Public" is not a valid mode for menu entries (ticket: choices are "inheriting" and "protected", no "public" mode). The form should be shown again with a validation error, and nothing should be saved.

**Observed**
The server answers with HTTP 500 (an Internal Server Error page) instead of a validation message.
