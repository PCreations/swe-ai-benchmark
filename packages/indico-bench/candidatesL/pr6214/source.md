# PR #6214: Allow filtering contribution list by custom fields (#6214)
Merged 2024-05-15; Python app lines changed: 201; app lines: 393

## PR description
closes #6213 

Contribution custom fields can now be filtered, and columns can now be hidden/showed:
![image](https://github.com/indico/indico/assets/53895656/512c1011-62b5-4808-b99d-4399c12e7f66)



## Linked issue #6213: Contributions: add filter capability on custom fields
The "contributions" page doesn't allow to filter by custom fields, as it is possible with abstracts. This would be extremely useful to have in contributions as well (e.g., filter out all contributions having the abstract already QA'd, or special cases/groups of abstracts). 

_Please note that under abstracts we have a blue "Customise list"  button, while under contributions we have a grey "Filters" one. The two act for the same function, while in contributions the blue button is "New contribution". This is quite user-unfriendly._

**Note**: custom fields are even not exported so it's not even possible to "filter" contributions externally (e.g., Excel)


Note: check list generation in registration filters, should be similar

## Screening notes
Need: Event managers want to filter the contribution list by contribution custom fields (and show/hide those columns).
Interface a test would need: ['contribution list filter keys for custom fields (field id/value)', 'ContributionListGenerator']
