# Hidden bench tests: submitting an abstract whose author email contains a zero-width space must not crash.

import json
from datetime import timedelta

import pytest

from indico.modules.events.abstracts.models.abstracts import Abstract, AbstractState
from indico.modules.events.abstracts.util import build_default_email_template
from indico.modules.events.features.util import set_feature_enabled
from indico.util.date_time import now_utc
from indico.web.flask.util import url_for


pytestmark = pytest.mark.usefixtures('no_csrf_check')

CSRF_TOKEN = '00000000-0000-4000-8000-000000000000'


@pytest.fixture
def cfa_event(db, dummy_event):
    set_feature_enabled(dummy_event, 'abstracts', True)
    dummy_event.cfa.schedule(now_utc(False) - timedelta(days=1), now_utc(False) + timedelta(days=1), None)
    tpl = build_default_email_template(dummy_event, 'submit')
    tpl.title = 'submitted'
    tpl.rules = [{'state': [AbstractState.submitted.value]}]
    tpl.stop_on_match = True
    tpl.position = 0
    dummy_event.abstract_email_templates.append(tpl)
    db.session.flush()
    return dummy_event


def _submit(test_client, user, event, email):
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)
        sess['_csrf_token'] = CSRF_TOKEN
    person_links = [{'first_name': 'Jane', 'last_name': 'Doe', 'email': email, 'affiliation': 'CERN',
                     'roles': ['primary', 'speaker']}]
    data = {'csrf_token': CSRF_TOKEN, 'title': 'My abstract', 'description': 'Some content', 'person_links': json.dumps(person_links)}
    url = url_for('abstracts.submit', event)
    try:
        return test_client.post(url, data=data)
    except Exception as exc:
        pytest.fail(f'submitting the abstract raised {exc!r}')


def test_submit_abstract_author_email_with_zero_width_space(test_client, dummy_user, cfa_event, smtp):
    resp = _submit(test_client, dummy_user, cfa_event, 'jane.doe​@example.com')
    assert resp.status_code < 500, resp.data
    for abstract in Abstract.query.with_parent(cfa_event):
        for link in abstract.person_links:
            assert '​' not in link.email


def test_submit_abstract_author_valid_email(test_client, dummy_user, cfa_event, smtp):
    resp = _submit(test_client, dummy_user, cfa_event, 'jane.doe@example.com')
    assert resp.status_code == 200, resp.data
    abstract = Abstract.query.with_parent(cfa_event).one()
    assert [link.email for link in abstract.person_links] == ['jane.doe@example.com']
