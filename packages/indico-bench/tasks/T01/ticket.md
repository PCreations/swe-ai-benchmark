# EmailBackend cannot be configured with use_ssl=True

**Is your feature request related to a problem?**
The [EmailBackend]([link removed] already offers the option to configure the usage of SSL/TLS via a member variable . Unfortunately, this variable is not exposed throughout a configuration variable.  STARTTLS can be configured using the variable `SMTP_USE_TLS`. Our mail server does not accept STARTTLS and thus, sending mails cannot be configured without manual code changes.

**Describe the solution you'd like**
I'd like to introduce an optional configuration variable called `SMTP_USE_SSL` which is set to `False` by default and which is also not exposed throughout the setup process. This way, I would expect to not cause any irritating new behavior.

**Describe alternatives you've considered**
Currently, we patch the Indico code base manually. It would be nice, to not be required to do so in the future.
