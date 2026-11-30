# PR #6566: Add Location ACLs (#6566)
Merged 2025-03-07; Python app lines changed: 329; app lines: 502

## PR description
This pr is to add a permissions at the location-level in the RB to determine who can manage it and giving access to the Location part of the RB. 

## Screening notes
Need: Room booking admins want to delegate management of a location (its rooms and settings) to specific users/groups via a location ACL, without making them full RB admins.
Interface a test would need: ['Location.acl_entries / LocationPrincipal', "location permission 'manage'", '/rooms/api/permission-types/location', 'Location.can_manage(user)']
