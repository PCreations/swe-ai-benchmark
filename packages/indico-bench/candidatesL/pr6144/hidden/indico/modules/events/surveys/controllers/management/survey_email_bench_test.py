# Hidden bench tests: customizable survey e-mail (metadata, preview, send).

import pytest

from indico.core.db import db
from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.surveys.models.surveys import Survey


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'
pytestmark = pytest.mark.usefixtures('no_csrf_check')


@pytest.fixture
def survey(dummy_event, dummy_user):
    set_feature_enabled(dummy_event, 'surveys', True)
    dummy_event.update_principal(dummy_user, full_access=True)
    survey = Survey(event=dummy_event, title='Satisfaction survey')
    db.session.flush()
    return survey


def _login(test_client, user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)


def _url(survey, action):
    return f'/event/{survey.event_id}/manage/surveys/{survey.id}/email/{action}'


def _send(test_client, survey, **data):
    payload = {'from_address': survey.event.creator.email, 'subject': 'Please tell us about {survey_title}',
               'body': '<p>Hello, please fill in {survey_link}</p>', 'bcc_addresses': [], 'copy_for_sender': False,
               'email_all_participants': False, 'recipients_addresses': []}
    payload.update(data)
    return test_client.post(_url(survey, 'send'), json=payload)


def _recipients(smtp):
    return sorted(msg['To'] for msg in smtp.outbox)


def test_metadata(test_client, dummy_user, survey):
    _login(test_client, dummy_user)
    resp = test_client.post(_url(survey, 'metadata'))
    assert resp.status_code == 200, resp.data
    data = resp.json
    assert data['subject']
    assert '{survey_link}' in data['body']
    assert survey.event.creator.email in [s[0] for s in data['senders']]
    names = {p['name'] for p in data['placeholders']}
    assert {'survey_link', 'survey_title', 'event_title'} <= names


def test_preview_replaces_placeholders(test_client, dummy_user, survey):
    _login(test_client, dummy_user)
    resp = test_client.post(_url(survey, 'preview'), json={'subject': 'About {survey_title}',
                                                           'body': '<p>Go to {survey_link}</p>'})
    assert resp.status_code == 200, resp.data
    assert 'Satisfaction survey' in resp.json['subject']
    assert '{survey_link}' not in resp.json['body']
    assert f'/event/{survey.event_id}/surveys/{survey.id}' in resp.json['body']


def test_preview_custom_link_text(test_client, dummy_user, survey):
    _login(test_client, dummy_user)
    resp = test_client.post(_url(survey, 'preview'), json={'subject': 'Survey',
                                                           'body': '<p>{survey_link:Take the survey now}</p>'})
    assert resp.status_code == 200, resp.data
    body = resp.json['body']
    assert '>Take the survey now</a>' in body
    assert f'/event/{survey.event_id}/surveys/{survey.id}' in body


def test_send_to_given_addresses(test_client, dummy_user, survey, smtp):
    _login(test_client, dummy_user)
    resp = _send(test_client, survey, recipients_addresses=['alice@example.test', 'bob@example.test'])
    assert resp.status_code == 200, resp.data
    assert resp.json['count'] == 2
    assert _recipients(smtp) == ['alice@example.test', 'bob@example.test']
    body = smtp.outbox[0].get_payload(decode=True).decode() if not smtp.outbox[0].is_multipart() else \
        ''.join(p.get_payload(decode=True).decode() for p in smtp.outbox[0].walk() if not p.is_multipart())
    assert f'/event/{survey.event_id}/surveys/{survey.id}' in body
    assert 'Satisfaction survey' in smtp.outbox[0]['Subject']


def test_send_to_all_participants(test_client, dummy_user, survey, dummy_reg, create_user, create_registration, smtp,
                                  dummy_regform):
    other = create_user(77, email='participant2@example.test')
    survey.event.registrations.append(create_registration(other, dummy_regform))
    db.session.flush()
    _login(test_client, dummy_user)
    resp = _send(test_client, survey, email_all_participants=True, recipients_addresses=['extra@example.test'])
    assert resp.status_code == 200, resp.data
    assert resp.json['count'] == 3
    assert _recipients(smtp) == sorted([dummy_reg.email, 'participant2@example.test', 'extra@example.test'])


def test_send_requires_survey_link(test_client, dummy_user, survey, smtp):
    _login(test_client, dummy_user)
    resp = _send(test_client, survey, body='<p>No link here</p>', recipients_addresses=['alice@example.test'])
    assert resp.status_code == 422
    assert smtp.outbox == []


def test_send_refuses_invalid_sender(test_client, dummy_user, survey, smtp):
    _login(test_client, dummy_user)
    resp = _send(test_client, survey, from_address='evil@example.test', recipients_addresses=['alice@example.test'])
    assert resp.status_code == 422
    assert smtp.outbox == []


def test_non_manager_cannot_send(test_client, create_user, survey, smtp):
    _login(test_client, create_user(88, email='nobody@example.test'))
    resp = _send(test_client, survey, recipients_addresses=['alice@example.test'])
    assert resp.status_code == 403
    assert smtp.outbox == []
