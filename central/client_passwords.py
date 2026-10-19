"""A client's website password, kept two ways:

  * a one-way hash in the registry: what sign-in checks;
  * the password itself in AWS Parameter Store (SecureString, encrypted with AWS KMS,
    readable only with central's AWS access), so an admin can tell a client their current
    password. Every look at it from the control room is written to the audit log.

Every change (made by an admin, generated for a new client, or made by the client on the
sign-in screen) goes through save(), so the two always match.
"""

import secrets as _random

from . import security

NAME = "portal_password"
MIN_DIGITS = 6
MIN_LENGTH = 10


def new_password(client_id):
    """<client id>@<random digits>, e.g. "bard@482913". Client ids are unique and can't
    contain "@", so no two clients ever get the same password."""
    digits = max(MIN_DIGITS, MIN_LENGTH - len(client_id) - 1)
    return f"{client_id}@" + "".join(str(_random.randbelow(10)) for _ in range(digits))


def save(registry, store, client_id, password):
    """Set a client's password. Parameter Store first: if AWS can't be reached, nothing
    changes (CloudError) and the old password keeps working."""
    store.put(client_id, NAME, password)
    registry.set_portal_password(client_id, security.hash_password(password))


def current(store, client_id):
    """The client's current password, or None if it was set before passwords were kept."""
    return store.get(client_id, NAME)
