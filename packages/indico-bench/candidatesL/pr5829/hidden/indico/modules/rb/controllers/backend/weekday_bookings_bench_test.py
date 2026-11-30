# Hidden bench tests: weekly room bookings on several weekdays.

from datetime import date, datetime, time, timedelta

import pytest

from indico.core.db import db
from indico.modules.rb.models.reservation_occurrences import ReservationOccurrence
from indico.modules.rb.models.reservations import RepeatFrequency, Reservation


pytest_plugins = 'indico.modules.rb.testing.fixtures'

CSRF = 'bench-csrf-token'


@pytest.fixture
def client(test_client, dummy_user):
    with test_client.session_transaction() as sess:
        sess.set_session_user(dummy_user)
        sess['_csrf_token'] = CSRF
    return test_client


def _next_monday():
    today = date.today()
    return today + timedelta(days=(7 - today.weekday()) % 7 + 7)


def _dt(d, h):
    return datetime.combine(d, time(h, 0))


def _create(client, room, start, end, frequency='WEEK', interval=1, weekdays=None):
    payload = {'start_dt': start.isoformat(), 'end_dt': end.isoformat(), 'repeat_frequency': frequency,
               'repeat_interval': interval, 'room_id': room.id, 'reason': 'Weekly course'}
    if weekdays is not None:
        payload['recurrence_weekdays'] = weekdays
    return client.post('/rooms/api/booking/create', json=payload, headers={'X-CSRF-Token': CSRF})


def _occurrence_dates(reservation):
    return sorted(occ.start_dt.date() for occ in reservation.occurrences.filter(ReservationOccurrence.is_valid))


@pytest.mark.usefixtures('smtp')
def test_weekly_booking_on_selected_weekdays(client, dummy_room):
    monday = _next_monday()
    resp = _create(client, dummy_room, _dt(monday, 10), _dt(monday + timedelta(days=13), 11), weekdays=['mon', 'wed'])
    assert resp.status_code == 200, resp.data
    assert resp.json['booking']['recurrence_weekdays'] == ['mon', 'wed']
    resv = Reservation.query.filter_by(room=dummy_room).one()
    assert resv.recurrence_weekdays == ['mon', 'wed']
    assert _occurrence_dates(resv) == [monday, monday + timedelta(days=2), monday + timedelta(days=7),
                                       monday + timedelta(days=9)]


@pytest.mark.usefixtures('smtp')
def test_every_two_weeks_on_selected_weekdays(client, dummy_room):
    monday = _next_monday()
    resp = _create(client, dummy_room, _dt(monday, 10), _dt(monday + timedelta(days=27), 11), interval=2,
                   weekdays=['thu', 'tue'])
    assert resp.status_code == 200, resp.data
    resv = Reservation.query.filter_by(room=dummy_room).one()
    assert _occurrence_dates(resv) == [monday + timedelta(days=n) for n in (1, 3, 15, 17)]


@pytest.mark.usefixtures('smtp')
def test_booking_dates_clamped_to_occurrences(client, dummy_room):
    sunday = _next_monday() - timedelta(days=1)
    end = sunday + timedelta(days=6)  # saturday
    resp = _create(client, dummy_room, _dt(sunday, 10), _dt(end, 11), weekdays=['thu', 'tue'])
    assert resp.status_code == 200, resp.data
    resv = Reservation.query.filter_by(room=dummy_room).one()
    tuesday = sunday + timedelta(days=2)
    assert _occurrence_dates(resv) == [tuesday, tuesday + timedelta(days=2)]
    assert resv.start_dt.date() == tuesday
    assert resv.end_dt.date() == tuesday + timedelta(days=2)


@pytest.mark.usefixtures('smtp')
def test_weekdays_ignored_for_daily_booking(client, dummy_room):
    monday = _next_monday()
    resp = _create(client, dummy_room, _dt(monday, 10), _dt(monday + timedelta(days=4), 11), frequency='DAY',
                   weekdays=['mon'])
    assert resp.status_code == 200, resp.data
    resv = Reservation.query.filter_by(room=dummy_room).one()
    assert resv.recurrence_weekdays is None
    assert len(_occurrence_dates(resv)) == 5


@pytest.mark.parametrize('weekdays', (['mon', 'xyz'], ['mon', 'mon']))
def test_invalid_weekdays_refused(client, dummy_room, weekdays):
    monday = _next_monday()
    resp = _create(client, dummy_room, _dt(monday, 10), _dt(monday + timedelta(days=13), 11), weekdays=weekdays)
    assert resp.status_code == 422
    assert not Reservation.query.filter_by(room=dummy_room).count()


def test_date_range_without_selected_weekday_refused(client, dummy_room):
    monday = _next_monday()
    resp = _create(client, dummy_room, _dt(monday, 10), _dt(monday + timedelta(days=1), 11), weekdays=['fri'])
    assert resp.status_code >= 400
    resp = client.get('/rooms/api/rooms/search', query_string={
        'start_dt': _dt(monday, 10).isoformat(), 'end_dt': _dt(monday + timedelta(days=1), 11).isoformat(),
        'repeat_frequency': 'WEEK', 'repeat_interval': 1, 'recurrence_weekdays': ['fri']})
    assert resp.status_code >= 400


def test_room_search_days_follow_weekdays(client, dummy_room):
    monday = _next_monday()
    resp = client.get('/rooms/api/rooms/search', query_string={
        'start_dt': _dt(monday, 10).isoformat(), 'end_dt': _dt(monday + timedelta(days=13), 11).isoformat(),
        'repeat_frequency': 'WEEK', 'repeat_interval': 1, 'recurrence_weekdays': ['tue', 'fri']})
    assert resp.status_code == 200, resp.data
    expected = [monday + timedelta(days=n) for n in (1, 4, 8, 11)]
    assert resp.json['availability_days'] == [d.isoformat() for d in expected]
    assert dummy_room.id in resp.json['rooms']


def test_booking_details_weekdays_and_legacy_weekly(client, create_reservation):
    monday = _next_monday()
    legacy = create_reservation(start_dt=_dt(monday + timedelta(days=3), 10),
                                end_dt=_dt(monday + timedelta(days=17), 11),
                                repeat_frequency=RepeatFrequency.WEEK, repeat_interval=1)
    db.session.flush()
    resp = client.get(f'/rooms/api/bookings/{legacy.id}')
    assert resp.status_code == 200, resp.data
    assert resp.json['recurrence_weekdays'] == ['thu']


@pytest.mark.usefixtures('smtp')
def test_edit_booking_weekdays(client, dummy_room):
    monday = _next_monday()
    end = monday + timedelta(days=13)
    resp = _create(client, dummy_room, _dt(monday, 10), _dt(end, 11), weekdays=['mon'])
    assert resp.status_code == 200, resp.data
    resv = Reservation.query.filter_by(room=dummy_room).one()
    resp = client.patch(f'/rooms/api/bookings/{resv.id}', headers={'X-CSRF-Token': CSRF}, json={
        'start_dt': _dt(monday, 10).isoformat(), 'end_dt': _dt(end, 11).isoformat(), 'repeat_frequency': 'WEEK',
        'repeat_interval': 1, 'recurrence_weekdays': ['mon', 'fri'], 'room_id': dummy_room.id,
        'reason': 'Weekly course'})
    assert resp.status_code == 200, resp.data
    db.session.expire_all()
    resv = Reservation.query.filter_by(room=dummy_room).one()
    assert resv.recurrence_weekdays == ['mon', 'fri']
    assert _occurrence_dates(resv) == [monday, monday + timedelta(days=4), monday + timedelta(days=7),
                                       monday + timedelta(days=11)]


def test_creation_email_mentions_weekdays(client, dummy_room, smtp):
    monday = _next_monday()
    resp = _create(client, dummy_room, _dt(monday, 10), _dt(monday + timedelta(days=13), 11), weekdays=['wed', 'mon'])
    assert resp.status_code == 200, resp.data
    bodies = [msg.get_payload(decode=True).decode() if not msg.is_multipart()
              else msg.get_payload()[0].get_payload(decode=True).decode() for msg in smtp.outbox]
    assert any('weekly (Mon, Wed)' in ' '.join(body.split()) for body in bodies), bodies
