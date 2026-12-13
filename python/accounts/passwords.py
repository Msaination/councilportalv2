"""Onboarding credential handed to new users.

They are forced to change it on first login (UserProfile.must_change_password),
so this is a bootstrap secret, never a long-lived one. Deliberately simple:
councillors type it by hand at their first sign-in.

settings.DEFAULT_NEW_USER_PASSWORD reads this value; an environment variable
of the same name overrides it per deployment.
"""

BOOTSTRAP_PASSWORD = '@elm2026'
