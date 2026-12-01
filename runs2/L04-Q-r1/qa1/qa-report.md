## Bug 1: Event manager cannot search users in the event protection dialog
**Steps to reproduce**
1. Log in as `manager` (qa-password-123).
2. Open http://indico-qa.test:18080/event/1/manage/protection (Bench Conference 2027, Protection).
3. Click the "User" button to add a user to the access/manager list.
4. In the "Select users" dialog, type "Durand" in "Family name" and click Search.

**Expected**
Manager of the event can still search users with public search disabled; search dialogs in event management keep working for them.
**Observed**
The dialog shows "Access Denied – You are not allowed to access this page." (the search request `/user/search/?last_name=Durand&favorites_first=true` returns 403). Only the "favourites" list (Morgan Manager) is shown. The same account can obtain a token from `/user/search/token?event_id=1` and then search successfully with `token=...`, but the dialog does not do so.

## Bug 2: Favorite users page still offers "Add Indico user" to a regular user
**Steps to reproduce**
1. Log in as `alice`.
2. Open My profile > Favourites (/user/favorites/).
3. Click "Add Indico user"; in the dialog enter "Bob" as Given name and click Search.

**Expected**
With public user search disabled, the interface no longer offers searching existing users for favorite users (ticket, non-manager places).
**Observed**
The "Add Indico user" button and a full search dialog are shown; clicking Search ends with "Access Denied – You are not allowed to access this page." (403).
