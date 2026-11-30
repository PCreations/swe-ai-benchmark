# Hidden bench tests: accepting a registration request whose email is already used by an existing user.

import pytest
from flask import url_for

from indico.modules.auth.models.registration_requests import RegistrationRequest
from indico.modules.users.models.emails import UserEmail
from indico.modules.users.models.users import User


pytestmark = pytest.mark.usefixtures('no_csrf_check')


def _create_request(db, email, username):
    req = RegistrationRequest(email=email)
    req.comment = ''
    req.populate_from_dict({
        'extra_emails': [],
        'user_data': {'first_name': 'Bart', 'last_name': 'Simpson', 'affiliation': 'UCSC'},
        'identity_data': {'provider': 'indico', 'identifier': username, 'password_hash': ''},
        'settings': {'timezone': 'UTC', 'lang': 'en_GB'},
    })
    db.session.add(req)
    db.session.flush()
    return req


def _accept(test_client, admin, req):
    with test_client.session_transaction() as sess:
        sess.set_session_user(admin)
    try:
        return test_client.post(url_for('users.accept_registration_request', request_id=req.id))
    except Exception as exc:
        pytest.fail(f'accepting the registration request raised {exc!r}')


def test_accept_registration_request_email_in_use(db, test_client, create_user):
    admin = create_user(1001, first_name='Admin', last_name='Istrator', admin=True)
    existing = create_user(1002, first_name='Bart', last_name='Simpson', email='bart.simpson@example.test')
    req = _create_request(db, 'bart.simpson@example.test', 'bsimpson')
    num_users = User.query.filter(~User.is_deleted).count()

    resp = _accept(test_client, admin, req)
    assert resp.status_code < 500, resp.data
    emails = UserEmail.query.filter_by(email='bart.simpson@example.test', is_user_deleted=False).all()
    assert [e.user for e in emails] == [existing]
    assert User.query.filter(~User.is_deleted).count() == num_users


def test_accept_registration_request_new_email(db, test_client, create_user, smtp):
    admin = create_user(1001, first_name='Admin', last_name='Istrator', admin=True)
    req = _create_request(db, 'lisa.simpson@example.test', 'lsimpson')

    resp = _accept(test_client, admin, req)
    assert resp.status_code == 200
    email = UserEmail.query.filter_by(email='lisa.simpson@example.test', is_user_deleted=False).one()
    assert email.user.first_name == 'Bart'
