# Add `CATEGORY` information when exporting in iCal format

**Is your feature request related to a problem? Please describe.**

I want to handle events from different Indico categories differently; for example, colour-coding, alert strategy, marking my time as busy, ...

**Describe the solution you'd like**

Add iCal `CATEGORY` properties to events, which identifies the Indico category from which the event is placed.

**Describe alternatives you've considered**

One alternative is to create multiple subscriptions for each Indico category.  However, this quickly becomes difficult as the number of desired Indico categories increases.

** Additional context **

Indico categorises are hierarchical.  I'm not sure to what extent iCal CATEGORY property values support this concept, or if a naming conversion exists in iCal clients for handling such hierarchies; however, it would be sensible to investigate whether something already exists.
