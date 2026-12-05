## Bug 1: The "No value" choice of a single-choice custom field filter never matches any contribution
**Steps to reproduce** (from the seeded state)
1. Log in as `manager` (password `qa-password-123`) and open http://indico-qa.test:18110/event/1/manage/contributions/.
2. Open the "Settings" menu, then "Custom fields", and add a Single Choice field "QA done" with the options "yes" and "no". Choose a display type and an alignment, then save.
3. Create 3 contributions (button "New contribution"): "C1" and "C3" with no value for "QA done", and "C2" with "QA done" = yes. You set the value under "Advanced" in the creation dialog.
4. Click "Filters" in the contribution list. In the "Contribution fields" section, click the funnel icon next to "QA done".
5. The choices are "No value", "yes" and "no". Tick only "No value" and click "Apply".

**Expected**
The ticket says that the filtering choices of a single-choice field act on the contribution's value. The dialog offers "No value" as a choice, so I expected the list to show the contributions that have no value for that field: C1 and C3.

**Observed**
The list is empty. The same happens for any single-choice field when only "No value" is selected. In my data, 3 of 5 contributions have no value for the field. I sent the same filter as a POST to `/event/1/manage/contributions/customize` with `field_<id>=None`, and the result was also empty. Ticking "No value" together with "yes" shows only the "yes" contributions.
