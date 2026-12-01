## Bug 1: Regular users can still search all Indico users although public user search is disabled
**Steps to reproduce**
1. The instance runs with `ALLOW_PUBLIC_USER_SEARCH = False`.
2. Log in as `alice` (regular user, no management rights anywhere) at /login/.
3. In the same browser session open http://indico-qa.test:18080/user/search/?first_name=Bob (or `?email=bob@example.org&exact=1`).
4. Repeat as `carol`, and as `manager` without any token.
5. Also try with `&token=abc` (invalid token) appended, or with a token that was obtained by `manager` from /user/search/token?event_id=1.

**Expected**
Users with no management rights in the context they search from are refused with 403 (ticket: "User search … refuses (403) users who have no management rights"). Only requests carrying a valid token of the current user (or admins, room-booking users) should be accepted. An invalid token, or someone else's token, must not work.

**Observed**
Every case returns HTTP 200 with the full user data of Bob Durand (name, email, id, affiliation). Alice and Carol get results with no token, with an invalid token ("abc"), and with the manager's token. Only an anonymous visitor gets 403. The user directory remains fully searchable by any logged-in user.

(Checked and working as expected: /user/search/token returns 403 for alice and 403 for manager on categories, 200 for manager on event 1 and for admin; the registration check-email returns `email-other-user-restricted` for alice with Bob's e-mail, without his name, and the form shows "You cannot register with this email address."; own and unknown e-mails and management check-email behave as before; the unlisted-events warning appears; `/rooms/api/user/` contains `search_token`.)
