## Bug 1: Unknown default template name answers 404 instead of 403 for users who may not manage templates
**Steps to reproduce**
1. Log in as `alice` (regular user, not in the document templates authorised users) or as `manager`.
2. Open http://indico-qa.test:18110/receipts/default-templates/nope.
3. Compare with http://indico-qa.test:18110/receipts/default-templates/receipt, which gives 403.

**Expected**
Users who may not manage document templates are refused (403) on this endpoint; only users allowed to manage templates should see a "not found" answer for an unknown name.

**Observed**
For `alice` and `manager`, `/receipts/default-templates/nope` returns 404, while `/receipts/default-templates/receipt` returns 403. The answer reveals to unauthorised users which names exist.

## Bug 2: Management page for an unknown default template loads with HTTP 200
**Steps to reproduce**
1. Log in as `admin`.
2. Open http://indico-qa.test:18110/event/1/manage/receipts/add/nope (same for /category/1/manage/receipts/add/nope).

**Expected**
An unknown default template name gives a "not found" (404) error.

**Observed**
The page is returned with HTTP 200 and an empty editor; only after loading, a "Not Found / Unknown default template" error dialog appears.
