## Bug 1: Event manager cannot search users in the event protection "Add user" dialog
**Steps to reproduce**
1. With `ALLOW_PUBLIC_USER_SEARCH = False`, log in as `manager` / `qa-password-123`.
2. Open http://indico-qa.test:18110/event/1/manage/protection (event "Bench Conference 2027", which this account manages).
3. Click "Add", then "User". In the "Select users" dialog type "Durand" in "Family name" and press Enter.
**Expected**
Users who can manage the event can still search for users in the event management pickers, so Bob Durand is listed (ticket: "The search dialogs in the web interface keep working for those users (pickers in event/category management…)").
**Observed**
The dialog shows "Access Denied – You are not allowed to search for users." The request `/user/search/?last_name=Durand&favorites_first=true` returns 403 and carries no `token` parameter. The same account does get a token from `/user/search/token?event_id=1`, and the search succeeds when that token is added by hand. The web dialog doesn't send it.
