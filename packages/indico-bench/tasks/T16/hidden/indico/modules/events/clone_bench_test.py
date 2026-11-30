# Hidden bench tests: importing "ACLs and protection settings" from a public event into an unlisted event
# must not end in a database (check constraint) error.

import pytest
from flask import session
from sqlalchemy.exc import SQLAlchemyError

from indico.core.db import db
from indico.core.db.sqlalchemy.protection import ProtectionMode
from indico.modules.events.operations import clone_into_event


def _import_protection(source, target):
    """Run the import; return the non-database exception raised (if any).

    A clear (non-database) error is an acceptable outcome according to the ticket; a database error is not.
    """
    try:
        with db.session.begin_nested():
            clone_into_event(source, target, {'event_protection'})
            db.session.flush()
    except SQLAlchemyError as exc:
        pytest.fail(f'Importing protection settings into an unlisted event caused a database error: {exc!r}')
    except Exception as exc:  # noqa: BLE001 - a clear error message is acceptable per the ticket
        return exc
    return None


@pytest.mark.usefixtures('request_context')
def test_import_protection_from_public_event_into_unlisted_event(db, dummy_user, create_event):
    session.set_session_user(dummy_user)
    source = create_event(1, title='Public event', creator_has_privileges=True)
    source.protection_mode = ProtectionMode.public
    target = create_event(2, title='Unlisted event', category=None, creator_has_privileges=True)
    db.session.flush()
    assert target.is_unlisted
    assert target.protection_mode == ProtectionMode.inheriting

    error = _import_protection(source, target)

    # whatever the outcome, the unlisted event must remain in a valid state
    db.session.expire_all()
    assert target.is_unlisted
    assert target.protection_mode == ProtectionMode.inheriting
    if error is not None:
        assert str(error).strip()


@pytest.mark.usefixtures('request_context')
def test_import_protection_from_public_event_into_listed_event(db, dummy_user, create_event):
    # existing behaviour: the protection mode is still imported into a listed event
    session.set_session_user(dummy_user)
    source = create_event(1, title='Public event', creator_has_privileges=True)
    source.protection_mode = ProtectionMode.public
    target = create_event(2, title='Listed event', creator_has_privileges=True)
    db.session.flush()

    clone_into_event(source, target, {'event_protection'})
    db.session.flush()
    assert target.protection_mode == ProtectionMode.public
