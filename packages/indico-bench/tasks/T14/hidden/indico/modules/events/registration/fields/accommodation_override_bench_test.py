import pytest
from marshmallow import ValidationError

from indico.modules.events.registration.controllers.management.fields import _fill_form_field_with_data
from indico.modules.events.registration.models.form_fields import RegistrationFormField
from indico.modules.events.registration.models.items import RegistrationFormSection
from indico.modules.events.registration.models.registrations import RegistrationData
from indico.modules.events.registration.util import make_registration_schema


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'

NO_ACC = '00000000-0000-0000-0000-000000000000'
HOTEL = '11111111-1111-1111-1111-111111111111'


def _make_accommodation_field(db, regform):
    section = RegistrationFormSection(registration_form=regform, title='Stay', is_manager_only=False)
    field = RegistrationFormField(parent=section, registration_form=regform)
    _fill_form_field_with_data(field, {
        'input_type': 'accommodation',
        'title': 'Accommodation',
        'arrival': {'start_date': '2025-11-20', 'end_date': '2025-11-22'},
        'departure': {'start_date': '2025-11-22', 'end_date': '2025-11-24'},
        'choices': [
            {'caption': 'None', 'id': NO_ACC, 'is_enabled': True, 'is_no_accommodation': True},
            {'caption': 'Hotel', 'id': HOTEL, 'is_enabled': True},
        ],
    })
    db.session.flush()
    return field


def _personal_data(regform, reg, first_name):
    data = {}
    for field in regform.active_fields:
        if field.type.name != 'field_pd':
            continue
        name = field.personal_data_type.name
        if name == 'email':
            data[field.html_field_name] = reg.email
        elif name == 'first_name':
            data[field.html_field_name] = first_name
        elif name == 'last_name':
            data[field.html_field_name] = reg.last_name
    return data


@pytest.mark.usefixtures('request_context')
def test_manager_can_edit_registration_with_out_of_range_accommodation(db, dummy_regform, dummy_reg):
    field = _make_accommodation_field(db, dummy_regform)
    # dates outside the configured range, e.g. previously set by a manager
    stored = {'choice': HOTEL, 'is_no_accommodation': False,
              'arrival_date': '2025-11-15', 'departure_date': '2025-11-30'}
    dummy_reg.data.append(RegistrationData(field_data=field.current_data, data=stored))
    db.session.flush()

    schema = make_registration_schema(dummy_regform, management=True, registration=dummy_reg)()
    data = _personal_data(dummy_regform, dummy_reg, 'Changed')
    data[field.html_field_name] = {'choice': HOTEL, 'isNoAccommodation': False,
                                   'arrivalDate': '2025-11-15', 'departureDate': '2025-11-30'}
    result = schema.load(data)  # must not raise
    acc = result[field.html_field_name]
    assert str(acc['arrivalDate']) == '2025-11-15'
    assert str(acc['departureDate']) == '2025-11-30'


@pytest.mark.usefixtures('request_context')
def test_regular_user_still_restricted_to_accommodation_range(db, dummy_regform, dummy_reg):
    field = _make_accommodation_field(db, dummy_regform)
    schema = make_registration_schema(dummy_regform, management=False)()
    data = _personal_data(dummy_regform, dummy_reg, 'New')
    data[_email_field_name(dummy_regform)] = 'someone-else@example.test'
    data[field.html_field_name] = {'choice': HOTEL, 'isNoAccommodation': False,
                                   'arrivalDate': '2025-11-15', 'departureDate': '2025-11-23'}
    with pytest.raises(ValidationError) as exc_info:
        schema.load(data)
    assert field.html_field_name in exc_info.value.messages

    data[field.html_field_name] = {'choice': HOTEL, 'isNoAccommodation': False,
                                   'arrivalDate': '2025-11-21', 'departureDate': '2025-11-23'}
    schema.load(data)


def _email_field_name(regform):
    return next(f.html_field_name for f in regform.active_fields
                if f.type.name == 'field_pd' and f.personal_data_type.name == 'email')
