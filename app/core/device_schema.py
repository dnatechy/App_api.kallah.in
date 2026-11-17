"""Read-only capability probe for the additive device-replacement rollout."""
from sqlalchemy import inspect


def has_device_replacement(db):
    # Do not cache absence: an operator can apply the reviewed ALTER separately.
    # Connection/mandatory-schema errors propagate; they never become success.
    return any(column['name'] == 'replaces_device_id'
               for column in inspect(db).get_columns('org_devices'))
