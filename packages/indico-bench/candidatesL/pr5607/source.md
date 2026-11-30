# PR #5607: Add event language settings + enforcing a language (#5607)
Merged 2023-02-02; Python app lines changed: 157; app lines: 285

## PR description
closes 

- #5606 

 1. Add an **event setting** for default and additional languages to the event settings page

<img width="779" alt="Screenshot 2023-01-23 at 7 45 15 PM" src="https://user-images.githubusercontent.com/20479333/214065947-0f395c95-3439-439d-bbc0-558d96568241.png">

<img width="790" alt="Screenshot 2023-01-23 at 7 45 27 PM" src="https://user-images.githubusercontent.com/20479333/214065928-1aca971b-23b4-4ea3-bf6b-c308c5910148.png">

<hr>

2. Add a **user preferences** that allows users to forcefully use their preferred language on the event display page

<img width="951" alt="Screenshot 2023-01-23 at 7 45 53 PM" src="https://user-images.githubusercontent.com/20479333/214065912-0f740192-cbb3-4d5c-8195-9a370f1fec0f.png">
 
<hr>

3. On the event display page, users can change to other languages from the **session bar**, but only event-supported languages will be available and all other languages will be disabled.

<img width="384" alt="Screenshot 2023-01-23 at 7 51 02 PM" src="https://user-images.githubusercontent.com/20479333/214065900-cfd2aa00-d6bd-4d1d-88c4-3bb8604a44f9.png">

<hr>

4. Additionally, when sending **automated emails** to registrants, the language selected will be based on the preferences of the user attached to the registration, if registration is without a user the event default is used. 

5. A **unit test** is added for the event's language selection behavior.



## Linked issue #5606: No event default language
[GitHub issue for [Angebotsanfrage für Arbeit an Indico: Event default language](https://talk.getindico.io/t/angebotsanfrage-fur-arbeit-an-indico-event-default-language/2899)]

*   Currently Indico only has a language setting for users, but no way to indicate the primary language of an event.
    *   Add a new event setting with the default language for the event
    *   Add a new event setting with the supported languages in the event
    *   Add a new user setting to always use the preferred language
    *   In end-user-facing parts of the event (i. e. not the management area), these new language settings should behave like this:
        *   User setting enabled: Always use the user’s language (ignore supported languages); otherwise use the user’s language if it’s supported, and fall back to the default language if it isn’t.
        *   When sending emails to a user, use the same logic to determine the language used there.
        *   When sending emails without knowing the user’s language, use the event’s default language.

## Screening notes
Need: Organizers want to set the event's default and supported languages (optionally enforced), and users can choose to always use their own language.
Interface a test would need: ['event_language_settings supported_locales, default_locale, force_language', '/event/<id>/manage/settings/languages', 'user setting force_language']
