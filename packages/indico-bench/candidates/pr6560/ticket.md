# Improve registration email notifications

**Is your feature request related to a problem? Please describe.**
When event managers fill the templates for notification emails, they expect the full markdown body they filled to be the sole content of the emails that will be delivered. However, turns out the system fills for them some content, and such action is not indicated elsewhere nor is intuitive and leads to confusion and many time incoherent content being sent.

[screenshot not available]
[screenshot not available]

**Describe the solution you'd like**
We propose to create a "Preview email" button near the markdown content that, when clicked, displays a dialog that shows how would the email look like before being sent. This way the user can check not only the full email body, but also how the markdown written gets rendered. This will allow to edit the body accordingly.

[screenshot not available]

**Describe alternatives you've considered**
Other alternatives would be not to include default content in the email template, and instead pre-fill the default text area widget with the current text. This solution would require to handle the placeholders accordingly, which is not so easy to do since those placeholders are currently rendered inside the jinja template, and would likely require to perform naive text replacements.
