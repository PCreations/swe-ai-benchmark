# Hidden bench tests: conditional registration form fields (show a field only if another field has some value).

from uuid import uuid4

import pytest

from indico.core.db import db
from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.form_fields import RegistrationFormField
from indico.modules.events.registration.models.forms import ModificationMode
from indico.modules.events.registration.models.items import RegistrationFormSection
from indico.util.date_time import now_utc


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'
pytestmark = pytest.mark.usefixtures('no_csrf_check', 'smtp')


@pytest.fixture
def regform(dummy_event, dummy_regform, dummy_user):
    set_feature_enabled(dummy_event, 'registration', True)
    dummy_event.update_principal(dummy_user, full_access=True)
    dummy_regform.start_dt = now_utc(False)
    dummy_regform.modification_mode = ModificationMode.allowed_always
    dummy_regform.require_captcha = False
    db.session.flush()
    return dummy_regform


@pytest.fixture
def section(regform):
    section = RegistrationFormSection(registration_form=regform, title='Extra', is_manager_only=False)
    db.session.flush()
    return section


@pytest.fixture
def registrant(create_user):
    return create_user(50, first_name='Reggie', last_name='Strant', email='reggie@example.test')


def _login(test_client, user):
    # each request must see the current database state, as a real request would
    db.session.expire_all()
    with test_client.session_transaction() as sess:
        sess.set_session_user(user)


def _fields_url(regform, section):
    return f'/event/{regform.event_id}/manage/registration/{regform.id}/form/sections/{section.id}/fields'


def _add_field(test_client, regform, section, **field_data):
    db.session.expire_all()
    return test_client.post(_fields_url(regform, section), json={'fieldData': field_data})


def _add_field_ok(test_client, regform, section, **field_data):
    resp = _add_field(test_client, regform, section, **field_data)
    assert resp.status_code == 200, resp.data
    field_id = resp.json['view_data']['id']
    return db.session.get(RegistrationFormField, field_id)


def _setup_financial_aid(test_client, dummy_user, regform, section):
    """A checkbox "Apply for financial aid" and a required text field shown only when it is checked."""
    _login(test_client, dummy_user)
    trigger = _add_field_ok(test_client, regform, section, input_type='checkbox', title='Apply for financial aid')
    details = _add_field_ok(test_client, regform, section, input_type='text', title='Why do you need aid?',
                            is_required=True, show_if_field_id=trigger.id, show_if_field_values=[True])
    return trigger, details


def _personal_data(user):
    return {'email': user.email, 'first_name': user.first_name, 'last_name': user.last_name}


def _register(test_client, user, regform, data):
    _login(test_client, user)
    return test_client.post(f'/event/{regform.event_id}/registrations/{regform.id}/',
                            json={**_personal_data(user), **data})


def test_manager_creates_conditional_field(test_client, dummy_user, regform, section):
    trigger, details = _setup_financial_aid(test_client, dummy_user, regform, section)
    db.session.expire_all()
    assert details.show_if_id == trigger.id
    assert details.show_if_values == [True]
    assert trigger.show_if_id is None
    assert details.view_data['showIfFieldId'] == trigger.id
    assert details.view_data['showIfFieldValues'] == [True]


def test_condition_cannot_be_a_text_field(test_client, dummy_user, regform, section):
    _login(test_client, dummy_user)
    text = _add_field_ok(test_client, regform, section, input_type='text', title='Some text')
    resp = _add_field(test_client, regform, section, input_type='text', title='Dependent',
                      show_if_field_id=text.id, show_if_field_values=['foo'])
    assert resp.status_code == 422


def test_condition_must_be_in_same_regform(test_client, dummy_user, regform, section, create_regform, dummy_event):
    _login(test_client, dummy_user)
    other_regform = create_regform(dummy_event, title='Other form')
    other_section = RegistrationFormSection(registration_form=other_regform, title='Other', is_manager_only=False)
    db.session.flush()
    other_trigger = _add_field_ok(test_client, other_regform, other_section, input_type='checkbox', title='Other')
    resp = _add_field(test_client, regform, section, input_type='text', title='Dependent',
                      show_if_field_id=other_trigger.id, show_if_field_values=[True])
    assert resp.status_code == 422


def test_condition_field_cannot_be_deleted_or_disabled(test_client, dummy_user, regform, section):
    trigger, details = _setup_financial_aid(test_client, dummy_user, regform, section)
    url = f'{_fields_url(regform, section)}/{trigger.id}'
    db.session.expire_all()
    resp = test_client.delete(url)
    assert resp.status_code == 400
    db.session.expire_all()
    resp = test_client.post(f'{url}/toggle', query_string={'enable': 'false'})
    assert resp.status_code == 400
    db.session.expire_all()
    assert not trigger.is_deleted
    assert trigger.is_enabled
    # once the dependent field is gone, the condition field can be deleted
    assert test_client.delete(f'{_fields_url(regform, section)}/{details.id}').status_code == 200
    db.session.expire_all()
    assert test_client.delete(url).status_code == 200
    db.session.expire_all()
    assert trigger.is_deleted


def test_register_hidden_required_field_not_required(test_client, dummy_user, registrant, regform, section):
    trigger, details = _setup_financial_aid(test_client, dummy_user, regform, section)
    resp = _register(test_client, registrant, regform, {trigger.html_field_name: False})
    assert resp.status_code == 200, resp.data
    db.session.expire_all()
    reg = regform.get_registration(user=registrant)
    assert reg is not None
    assert details.id not in reg.data_by_field


def test_register_shown_required_field_is_required(test_client, dummy_user, registrant, regform, section):
    trigger, details = _setup_financial_aid(test_client, dummy_user, regform, section)
    resp = _register(test_client, registrant, regform, {trigger.html_field_name: True})
    assert resp.status_code == 422
    assert details.html_field_name in str(resp.json)
    assert regform.get_registration(user=registrant) is None
    resp = _register(test_client, registrant, regform, {trigger.html_field_name: True,
                                                        details.html_field_name: 'I am a student'})
    assert resp.status_code == 200, resp.data
    db.session.expire_all()
    reg = regform.get_registration(user=registrant)
    assert reg.data_by_field[details.id].data == 'I am a student'


def test_register_data_for_hidden_field_refused(test_client, dummy_user, registrant, regform, section):
    trigger, details = _setup_financial_aid(test_client, dummy_user, regform, section)
    resp = _register(test_client, registrant, regform, {trigger.html_field_name: False,
                                                        details.html_field_name: 'sneaky'})
    assert resp.status_code == 422
    assert regform.get_registration(user=registrant) is None


def test_single_choice_condition(test_client, dummy_user, registrant, regform, section):
    _login(test_client, dummy_user)
    choices = {'Speaker': str(uuid4()), 'Participant': str(uuid4())}
    role = _add_field_ok(test_client, regform, section, input_type='single_choice', title='Role',
                         item_type='dropdown', with_extra_slots=False, choices=[
                             {'id': choices['Speaker'], 'caption': 'Speaker', 'is_enabled': True},
                             {'id': choices['Participant'], 'caption': 'Participant', 'is_enabled': True},
                         ])
    talk = _add_field_ok(test_client, regform, section, input_type='text', title='Talk title', is_required=True,
                         show_if_field_id=role.id, show_if_field_values=[choices['Speaker']])
    resp = _register(test_client, registrant, regform, {role.html_field_name: {choices['Speaker']: 1}})
    assert resp.status_code == 422
    resp = _register(test_client, registrant, regform, {role.html_field_name: {choices['Participant']: 1}})
    assert resp.status_code == 200, resp.data
    db.session.expire_all()
    reg = regform.get_registration(user=registrant)
    assert talk.id not in reg.data_by_field


def test_modify_registration_removes_data_of_hidden_fields(test_client, dummy_user, registrant, regform, section):
    trigger, details = _setup_financial_aid(test_client, dummy_user, regform, section)
    resp = _register(test_client, registrant, regform, {trigger.html_field_name: True,
                                                        details.html_field_name: 'I am a student'})
    assert resp.status_code == 200, resp.data
    db.session.expire_all()
    reg = regform.get_registration(user=registrant)
    assert reg.data_by_field[details.id].data == 'I am a student'
    db.session.expire_all()
    resp = test_client.post(f'/event/{regform.event_id}/registrations/{regform.id}/edit',
                            query_string={'token': reg.uuid}, json={trigger.html_field_name: False})
    assert resp.status_code == 200, resp.data
    db.session.expire_all()
    reg = regform.get_registration(user=registrant)
    assert reg.data_by_field[trigger.id].data is False
    assert details.id not in reg.data_by_field
