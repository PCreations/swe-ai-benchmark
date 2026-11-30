import json

import pytest

from indico.core.db import db
from indico.modules.events.abstracts.models.abstracts import AbstractState
from indico.modules.events.abstracts.models.email_templates import AbstractEmailTemplate
from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.models.events import EventType


INVITED_BODY = 'Dear {first_name}, please submit your abstract here: {invitation_url}'
CSRF_TOKEN = '11111111-2222-3333-4444-555555555555'
ACCEPTED_BODY = 'Dear {first_name}, your abstract has been accepted.'


@pytest.fixture
def conf(create_event, dummy_user):
    event = create_event(1, type_=EventType.conference)
    event.update_principal(dummy_user, full_access=True)
    set_feature_enabled(event, 'abstracts', True)
    return event


def _make_tpl(event, title, state, body):
    tpl = AbstractEmailTemplate(title=title, subject='Subject', body=body, reply_to_address='',
                                include_submitter=True, include_authors=False, include_coauthors=False,
                                extra_cc_emails=[], stop_on_match=True, rules=[{'state': [state.value]}])
    event.abstract_email_templates.append(tpl)
    db.session.flush()
    return tpl


def _login(test_client, user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)
        sess['_csrf_token'] = CSRF_TOKEN
    return CSRF_TOKEN


def _edit_text(test_client, csrf, event, tpl, body):
    return test_client.post(f'/event/{event.id}/manage/abstracts/email-templates/{tpl.id}/edit-text', data={
        'csrf_token': csrf,
        'reply_to_address': '',
        'include_submitter': 'y',
        'subject': 'Subject',
        'body': body,
    })


def _edit_rules(test_client, csrf, event, tpl, rules):
    return test_client.post(f'/event/{event.id}/manage/abstracts/email-templates/{tpl.id}/edit', data={
        'csrf_token': csrf,
        'title': tpl.title,
        'rules': json.dumps(rules),
    })


def test_invitation_url_rejected_in_non_invited_template(test_client, dummy_user, conf):
    tpl = _make_tpl(conf, 'Accepted', AbstractState.accepted, ACCEPTED_BODY)
    csrf = _login(test_client, dummy_user)
    _edit_text(test_client, csrf, conf, tpl, ACCEPTED_BODY + ' {invitation_url}')
    db.session.expire_all()
    assert '{invitation_url}' not in tpl.body
    assert tpl.body == ACCEPTED_BODY


def test_non_invited_template_text_can_still_be_edited(test_client, dummy_user, conf):
    tpl = _make_tpl(conf, 'Accepted', AbstractState.accepted, ACCEPTED_BODY)
    csrf = _login(test_client, dummy_user)
    resp = _edit_text(test_client, csrf, conf, tpl, ACCEPTED_BODY + ' Congratulations!')
    assert resp.status_code == 200
    db.session.expire_all()
    assert tpl.body == ACCEPTED_BODY + ' Congratulations!'


def test_invited_template_may_use_invitation_url(test_client, dummy_user, conf):
    tpl = _make_tpl(conf, 'Invited', AbstractState.invited, INVITED_BODY)
    csrf = _login(test_client, dummy_user)
    resp = _edit_text(test_client, csrf, conf, tpl, INVITED_BODY + ' Thanks!')
    assert resp.status_code == 200
    db.session.expire_all()
    assert tpl.body == INVITED_BODY + ' Thanks!'


def test_invited_rule_cannot_be_mixed_with_other_rules(test_client, dummy_user, conf):
    tpl = _make_tpl(conf, 'Invited', AbstractState.invited, INVITED_BODY)
    csrf = _login(test_client, dummy_user)
    _edit_rules(test_client, csrf, conf, tpl, [{'state': [AbstractState.invited.value]},
                                               {'state': [AbstractState.accepted.value]}])
    db.session.expire_all()
    assert tpl.rules == [{'state': [AbstractState.invited.value]}]
