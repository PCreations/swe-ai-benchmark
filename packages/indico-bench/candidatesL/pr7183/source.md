# PR #7183: Add Affiliations dashboard (#7183)
Merged 2026-01-23; Python app lines changed: 160; app lines: 988

## PR description
This PR adds a UI for managing an instance's affiliations. The dashboard allows for an admin to list, filter, and search for affiliations:

<img width="1356" height="759" alt="image" src="https://github.com/user-attachments/assets/cd3070dd-b709-4817-9992-c949203e9f0f" />

From this dashboard, admins can add new affiliations, edit existing entries, and delete ones they no longer need.

<img width="763" height="593" alt="image" src="https://github.com/user-attachments/assets/7529fe16-b1c3-464b-8710-448c036c8dc9" />

Currently the list can only be filtered by country. However filters can be extended via plugin.

<img width="504" height="320" alt="image" src="https://github.com/user-attachments/assets/bda835f8-f4af-4bab-9040-afff14effc2f" />

### Observations
- Had to temporarily add a `StringListField`, which is a stripped-down `EmailListField`. I know that this has been implemented before and is coming with the new timetable, but in the meantime I had to add a "placeholder" here.
- For setting the country I simply have a "country code" field, since there is no reusable "countries" field nor a "countries" API that I can fetch the available countries from. This could be improved in the future.
- The list is currently quite barebones - no pagination, no sorting... It probably won't handle a high number of affiliations very well.

## Screening notes
Need: Instance admins want a dashboard to list, search, filter by country, create, edit and delete predefined affiliations.
Interface a test would need: ['/admin/affiliations', '/api/admin/affiliations (GET/POST)', '/api/admin/affiliations/<id> (PATCH/DELETE)', 'JSON keys name, alt_names, street, postcode, city, country_code, meta']
