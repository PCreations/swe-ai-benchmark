# PR #6144: Allow sending customized survey email (#6144)
Merged 2024-04-23; Python app lines changed: 186; app lines: 397

## PR description
closes #6069 


## Linked issue #6069: Option to customise Survey Link Email
It would be good if there was the option to customise the email message when a survey goes live. 

Similar to what is possible for registration form notifications (with markdown syntax) 
![image](https://github.com/indico/indico/assets/105722748/ea06fb20-eeb5-46a1-be3c-843da46026c5)

Or perhaps somewhere to schedule a post-event email to be sent when a conference has finished, where we could add the survey information and it is automatically sent.

Maybe this is already possible and I missed it but the only option I see is customising https://github.com/indico/indico/blob/4a98ee257daaeb25686e10e6f6a8dc852e1547ac/indico/modules/events/surveys/templates/emails/survey_link_email.html which isn't ideal.  

Maybe a duplicate of #1951 , #788 , #4851 

## Screening notes
Need: Survey managers want to send a customizable email (subject/body with placeholders) to survey participants instead of a fixed survey link email.
Interface a test would need: ['/event/<id>/manage/surveys/<survey_id>/email/metadata|preview|send', 'placeholder names (e.g. survey link)']
