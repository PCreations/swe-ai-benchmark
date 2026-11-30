# Hidden bench tests: filtering the contribution management list by custom fields, and custom field columns.

import json

import pytest

from indico.core.db import db
from indico.modules.events.contributions.models.fields import ContributionField, ContributionFieldValue
from indico.modules.events.contributions.models.types import ContributionType


pytestmark = pytest.mark.usefixtures('no_csrf_check')

OPT_GREEN = '11111111-1111-1111-1111-111111111111'
OPT_BLUE = '22222222-2222-2222-2222-222222222222'
OPT_RED = '33333333-3333-3333-3333-333333333333'


@pytest.fixture
def setup(dummy_event, create_contribution, create_user, test_client):
    field = ContributionField(event=dummy_event, title='Favourite colour', field_type='single_choice', field_data={
        'display_type': 'select',
        'radio_display_type': 'vertical',
        'options': [{'id': OPT_GREEN, 'option': 'Greenish'},
                    {'id': OPT_BLUE, 'option': 'Blueish'},
                    {'id': OPT_RED, 'option': 'Reddish'}],
    })
    talk = ContributionType(name='Talk', event=dummy_event)
    db.session.add_all([field, talk])
    db.session.flush()
    contribs = {
        'green': create_contribution(dummy_event, 'Contrib Alpha', type=talk),
        'blue': create_contribution(dummy_event, 'Contrib Bravo'),
        'red': create_contribution(dummy_event, 'Contrib Charlie', type=talk),
        'none': create_contribution(dummy_event, 'Contrib Delta'),
    }
    for key, option in (('green', OPT_GREEN), ('blue', OPT_BLUE), ('red', OPT_RED)):
        contribs[key].field_values.append(ContributionFieldValue(contribution_field=field, data=option))
    manager = create_user(1001, first_name='Event', last_name='Manager')
    dummy_event.update_principal(manager, full_access=True)
    db.session.flush()
    with test_client.session_transaction() as sess:
        sess.set_session_user(manager)
    return {'event': dummy_event, 'field': field, 'talk': talk}


def _customize(test_client, event, data):
    resp = test_client.post(f'/event/{event.id}/manage/contributions/customize', data=data)
    assert resp.status_code == 200
    return resp.json['html']


def _titles(html):
    return {t for t in ('Contrib Alpha', 'Contrib Bravo', 'Contrib Charlie', 'Contrib Delta') if t in html}


def test_filter_by_custom_field_single_option(setup, test_client):
    field = setup['field']
    html = _customize(test_client, setup['event'], {f'field_{field.id}': [OPT_BLUE]})
    assert _titles(html) == {'Contrib Bravo'}


def test_filter_by_custom_field_several_options(setup, test_client):
    field = setup['field']
    html = _customize(test_client, setup['event'], {f'field_{field.id}': [OPT_GREEN, OPT_RED]})
    assert _titles(html) == {'Contrib Alpha', 'Contrib Charlie'}


def test_filter_by_custom_field_combined_with_type(setup, test_client):
    field = setup['field']
    html = _customize(test_client, setup['event'], {f'field_{field.id}': [OPT_GREEN, OPT_BLUE],
                                                   'field_type': [str(setup['talk'].id)]})
    assert _titles(html) == {'Contrib Alpha'}


def test_no_filter_shows_all(setup, test_client):
    html = _customize(test_client, setup['event'], {})
    assert _titles(html) == {'Contrib Alpha', 'Contrib Bravo', 'Contrib Charlie', 'Contrib Delta'}


def test_status_filter_still_works(setup, test_client):
    html = _customize(test_client, setup['event'], {'field_status': ['scheduled']})
    assert _titles(html) == set()
    html = _customize(test_client, setup['event'], {'field_status': ['unscheduled']})
    assert _titles(html) == {'Contrib Alpha', 'Contrib Bravo', 'Contrib Charlie', 'Contrib Delta'}


def test_custom_field_column_can_be_shown(setup, test_client):
    field = setup['field']
    html = _customize(test_client, setup['event'], {'visible_items': json.dumps([field.id])})
    assert 'Favourite colour' in html
    assert 'Greenish' in html
    assert 'Blueish' in html
    html = _customize(test_client, setup['event'], {'visible_items': json.dumps([])})
    assert 'Favourite colour' not in html
    assert 'Greenish' not in html


def test_customize_dialog_offers_custom_field_filter(setup, test_client):
    event = setup['event']
    field = setup['field']
    resp = test_client.get(f'/event/{event.id}/manage/contributions/customize')
    assert resp.status_code == 200
    html = resp.json['html']
    assert 'Favourite colour' in html
    assert f'name="field_{field.id}"' in html
    for option in (OPT_GREEN, OPT_BLUE, OPT_RED):
        assert f'value="{option}"' in html
