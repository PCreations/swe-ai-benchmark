# Hidden bench tests: the LOCAL_USERNAMES setting (disable usernames of local accounts, use the email address).

import re
from datetime import datetime

import pytest
from flask_multipass import InvalidCredentials, NoSuchUser
from pytz import utc

from indico.core.config import config
from indico.modules.auth import Identity
from indico.modules.auth.providers import IndicoAuthProvider
from indico.util.signing import secure_serializer
from indico.web.flask.templating import get_template_module


@pytest.fixture
def set_local_usernames(monkeypatch):
    def _set(value):
        monkeypatch.setattr(type(config), 'LOCAL_USERNAMES', property(lambda self: value), raising=False)
    return _set


@pytest.fixture(autouse=True)
def _no_pwned_check(mocker):
    mocker.patch('indico.util.passwords.check_password_pwned', return_value=False)


ALTERNATIVES = [
    {'name': 'SSO', 'identifier': 'foo.bar', 'last_login_dt': datetime(2025, 1, 9, 13, 37, tzinfo=utc)},
]


def _flat(text):
    return re.sub(r'\s+', ' ', text)


def test_local_usernames_enabled_by_default():
    assert config.LOCAL_USERNAMES is True


@pytest.mark.usefixtures('request_context')
@pytest.mark.parametrize('alternatives', ([], ALTERNATIVES))
def test_reset_password_email_without_usernames(set_local_usernames, dummy_user, alternatives):
    set_local_usernames(False)
    template = get_template_module('auth/emails/reset_password.txt', user=dummy_user, username='foobar1234',
                                   alternatives=alternatives, url='<link>')
    body = _flat(template.get_body())
    assert 'foobar1234' not in body
    assert 'username' not in body.lower()
    assert '<link>' in body


@pytest.mark.usefixtures('request_context')
def test_reset_password_email_with_usernames(set_local_usernames, dummy_user):
    set_local_usernames(True)
    template = get_template_module('auth/emails/reset_password.txt', user=dummy_user, username='foobar1234',
                                   alternatives=[], url='<link>')
    assert 'foobar1234' in template.get_body()


@pytest.mark.usefixtures('request_context')
def test_create_local_identity_email_without_usernames(set_local_usernames, dummy_user):
    set_local_usernames(False)
    template = get_template_module('auth/emails/create_local_identity.txt', user=dummy_user, alternatives=[],
                                   url='<link>')
    body = _flat(template.get_body())
    assert 'username' not in body.lower()
    assert 'password' in body.lower()
    assert '<link>' in body
    assert 'username' not in template.get_subject().lower()


@pytest.mark.parametrize(('local_usernames', 'login', 'expected_exc'), (
    (True, 'jdoe1', None),
    (True, 'jdoe@example.test', None),
    (False, 'jdoe@example.test', None),
    (False, 'jdoe-other@example.test', None),
    (False, 'jdoe1', NoSuchUser),
))
def test_login_without_usernames(app, mocker, set_local_usernames, create_user, create_identity, local_usernames,
                                 login, expected_exc):
    set_local_usernames(local_usernames)
    multipass = mocker.MagicMock()
    auth_provider = IndicoAuthProvider(multipass, 'Test provider', mocker.MagicMock())
    user = create_user(1001, email='jdoe@example.test')
    user.secondary_emails.add('jdoe-other@example.test')
    create_identity(user, 'Test provider', 'jdoe1', password='correct-horse-battery')
    with app.test_request_context():
        if expected_exc:
            with pytest.raises(expected_exc):
                auth_provider.process_local_login({'identifier': login, 'password': 'correct-horse-battery'})
        else:
            auth_provider.process_local_login({'identifier': login, 'password': 'correct-horse-battery'})
            multipass.handle_auth_success.assert_called_once()
            with pytest.raises(InvalidCredentials):
                auth_provider.process_local_login({'identifier': login, 'password': 'wrong-password'})


def _create_local_account(test_client, user, password):
    token = secure_serializer.dumps({'id': user.id}, salt='create-local-identity')
    resp = test_client.get('/create-local-account/', query_string={'token': token})
    assert resp.status_code == 200
    csrf_token = re.search(r'name="csrf_token" type="hidden" value="([^"]+)"', resp.get_data(as_text=True)).group(1)
    return test_client.post('/create-local-account/', query_string={'token': token}, data={
        'csrf_token': csrf_token,
        'password': password,
        'confirm_password': password,
    })


@pytest.mark.usefixtures('no_csrf_check')
def test_create_local_account_without_username(set_local_usernames, create_user, test_client):
    set_local_usernames(False)
    user = create_user(1001, email='jdoe@example.test')
    _create_local_account(test_client, user, 'correct-horse-battery')
    identity = Identity.query.filter_by(user=user, provider='indico').one()
    assert identity.password == 'correct-horse-battery'


@pytest.mark.usefixtures('no_csrf_check')
def test_create_local_account_password_with_email_refused(set_local_usernames, create_user, test_client):
    set_local_usernames(False)
    user = create_user(1001, email='jdoe@example.test')
    _create_local_account(test_client, user, 'xx-jdoe@example.test-xx')
    assert not Identity.query.filter_by(user=user, provider='indico').has_rows()
