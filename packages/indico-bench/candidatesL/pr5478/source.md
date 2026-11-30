# PR #5478: Improve email checking when adding persons (#5478)
Merged 2023-01-23; Python app lines changed: 136; app lines: 369

## PR description
 - Email is not mandatory, but if used it is checked like in registrations
 - Prevents adding two people with the same email
 - Checks for secondary emails and prevents adding the same user with a different email
 - Warns if the person already has an Indico account
 - Warns if the person is already linked to the event - in this case if there is already a person link, it will be updated with the new data and the old link will be deleted. This takes care of the issue where there are existing person links linked to deleted objects preventing users from changing emails when updating person links.

![image](https://user-images.githubusercontent.com/8739637/195558875-f301eae5-55b0-40a8-9b04-0078e8284788.png)
![image](https://user-images.githubusercontent.com/8739637/195559226-3b0fe953-6669-4f86-8349-a54c9144ecea.png)
![image](https://user-images.githubusercontent.com/8739637/187206158-75ee09dd-f5ca-4f62-8e42-99ffcc1cbbf6.png)
![image](https://user-images.githubusercontent.com/8739637/204815834-d5fbf75f-ad4b-4af0-a3b2-a0151d7a2cb6.png)




## Screening notes
Need: When adding speakers/authors manually, emails should be validated: no duplicates, detect secondary emails of existing users, warn about existing accounts or existing links.
Interface a test would need: ['/event/<id>/.../check-person-email', 'response keys (status, conflict, user)']
