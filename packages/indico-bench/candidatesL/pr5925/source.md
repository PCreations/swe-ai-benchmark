# PR #5925: Support forcing users to accept ToS + privacy policy (#5925)
Merged 2024-02-29; Python app lines changed: 256; app lines: 413

## PR description
Fixes #5923 .

## Linked issue #5923: Force user to accept a privacy policy when creating a profile
**Is your feature request related to a problem? Please describe.**
We'd like to set expectations when the user signs up, and give them the chance to bail before a profile is created if they aren't happy with the terms. We need the user to confirm a privacy policy beforehand.

**Describe the solution you'd like**
On https://indico.instance/register/ssoprovider I'd like there to be a checkbox that asks the user to confirm an configurable text with a checkbox, which in my case I'd use to link a privacy policy. I will likely need the flexibility to set arbitrary text and links, as it is important to write down what they are confirming.

The field should be sent to the server and verified there, so that people can't simply say they've disabled the checkbox and have not accepted the terms.

**Describe alternatives you've considered**
I'd like to simply do this in a plugin, since I imagine there might be a number of additional things that different instance owners might want to have on the signup page, but I haven't found a way to actually extend React forms and components from a plugin (something I really hate about React and webpack, previously coming from the browser extensions world. Hope I am just wrong!) 

**Additional context**

![image](https://github.com/indico/indico/assets/607198/0d8959b1-0a3a-4969-929c-a1cb3789cd53)



## Screening notes
Need: Admins want to require users to accept the terms of service and privacy policy (on signup and again when terms change) before using Indico.
Interface a test would need: ['legal_settings terms_require_accept, terms_effective_date', 'User.accepted_terms_dt', '/agreement']
