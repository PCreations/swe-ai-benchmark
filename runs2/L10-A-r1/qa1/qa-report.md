## Bug 1: Save button disabled when the prefilled default template is not modified
**Steps to reproduce**
1. Log in as `admin` / `qa-password-123`.
2. Open http://indico-qa.test:18110/event/1/manage/receipts/ and click "Add new", then choose "Receipt".
3. The editor opens at /event/1/manage/receipts/add/receipt with title "Receipt (v1)", filename "receipt", and the HTML, CSS and YAML filled in.
4. Without changing anything, try to click "Save".

**Expected**
The editor is prefilled with the default template, and saving creates a normal template of the event (ticket, last acceptance criterion).

**Observed**
The "Save" button is greyed out and cannot be clicked until some field is edited (for example the title). The same happens on /category/1/manage/receipts/add/receipt.
