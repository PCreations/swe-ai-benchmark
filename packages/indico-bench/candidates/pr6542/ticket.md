# Fix faulty checking for empty string and extend to more formats 

**Describe the bug**
The `check-format-strings` function should warn us when we remove `{}` from a translation string. Currently with empty braces this is not the case (see below). We also want to extend the feature so that we support `%(...)` notation.

**To Reproduce**
Steps to reproduce the behavior:
1. Go to a translation file
2. Change a `msgstr` that contains `{}` to not contain that `{}` anymore.
3. Run `indico i18n check-format-strings`
4. It should show that there were `No issues found!`

**Screenshots**
[screenshot not available]
