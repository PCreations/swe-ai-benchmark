## Bug 1: Choosing the "public" protection mode when adding a menu entry gives a server error
**Steps to reproduce**
1. Log in as `manager` (password `qa-password-123`) and open http://indico-qa.test:18110/event/1/manage/layout/menu/.
2. Submit the add-page form, `POST /event/1/manage/layout/menu/add?type=page`, with `title=X`, `is_enabled=y`, `protection_mode=public`, `acl=[]`, `html=<p>x</p>` and a valid csrf_token. (The UI only offers inheriting/protected, so send this by script or browser fetch with the header `X-Requested-With: XMLHttpRequest`.)
**Expected**
Menu entries have no "public" mode, so the value should be refused like any other invalid choice (`protection_mode=bogus` returns the form with a validation error). No entry is created.
**Observed**
HTTP 500, JSON body `{"error":{"message":"There was a database error while processing your request.","title":"Something went wrong"}}`.

## Bug 2: Access control list accepts a registration form that does not exist
**Steps to reproduce**
1. Log in as `manager` and submit `POST /event/1/manage/layout/menu/add?type=page` with `title=X`, `is_enabled=y`, `protection_mode=inheriting`, `acl=["RegistrationForm:99"]`, `html=<p>x</p>` and a valid csrf_token. Form 99 does not exist in the event.
**Expected**
An unknown principal in the access control list is rejected with a validation error, as `acl=garbage` is.
**Observed**
HTTP 200 and the entry is created, with no error.
