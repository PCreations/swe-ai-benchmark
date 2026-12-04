## Bug 1: Public contribution list "customize" dialog fails with a server error
**Steps to reproduce**
1. Open http://indico-qa.test:18100/event/1/contributions/ (public contribution list). Any user works, including an anonymous visitor.
2. Open the list's filter/customize dialog, or request `GET /event/1/contributions/customize` with the header `X-Requested-With: XMLHttpRequest`. (Without the header the same URL also returns HTTP 500.)

**Expected**
The public list keeps working as before; its customize/filter dialog opens and offers no custom field filters (ticket: "The public (non-management) contribution list is not affected").

**Observed**
HTTP 500, with the error message "UndefinedError: 'contrib_fields' is undefined". The dialog cannot be opened.
