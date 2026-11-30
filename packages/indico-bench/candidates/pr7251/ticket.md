# Add configuration value to disable gravatar

**Is your feature request related to a problem? Please describe.**
Behind a firewall accessing to arbitrary external sites are often well controlled. The non-reachable gravatar.com can cause various issues on the profile picture page (eg. broken UI elements, difficulties in uploading custom picture, even direct error message to the user). 

**Describe the solution you'd like**
Using the gravatar service could be optional and manageable from configuration (eg. `ENABLE_GRAVATAR`). 
If it's disabled:
* the profile picture page wouldn't display the related images
* the scheduled job wouldn't try fetching image updates
