# Hidden bench tests: iCal exports carry CATEGORIES identifying the event's Indico category.

import icalendar
from sqlalchemy import true

from indico.modules.categories.serialize import serialize_categories_ical
from indico.modules.events.ical import event_to_ical


def _vevents(ical_bytes):
    cal = icalendar.Calendar.from_ical(ical_bytes)
    return [c for c in cal.walk() if c.name == 'VEVENT']


def _category_values(vevent):
    """Return all CATEGORIES values of a VEVENT as a flat list of strings."""
    raw = vevent.get('categories')
    if raw is None:
        return []
    props = raw if isinstance(raw, list) else [raw]
    values = []
    for prop in props:
        cats = getattr(prop, 'cats', None)
        if cats is None:
            cats = [str(prop)]
        values.extend(str(c) for c in cats)
    return values


def test_event_ical_export_includes_category(db, create_event, create_category):
    category = create_category(title='Seminars')
    event = create_event(category=category, title='My talk')
    vevents = _vevents(event_to_ical(event, skip_access_check=True))
    assert len(vevents) == 1
    values = _category_values(vevents[0])
    assert values, 'expected a CATEGORIES property'
    assert any('Seminars' in v for v in values)


def test_event_ical_export_category_in_hierarchy(db, create_event, create_category):
    physics = create_category(title='Physics')
    seminars = create_category(title='Seminars', parent=physics)
    event = create_event(category=seminars)
    values = _category_values(_vevents(event_to_ical(event, skip_access_check=True))[0])
    assert any('Seminars' in v for v in values)


def test_category_ical_export_identifies_each_events_category(db, create_event, create_category, dummy_user):
    parent = create_category(title='Physics')
    cat_a = create_category(title='Seminars', parent=parent)
    cat_b = create_category(title='Colloquia', parent=parent)
    ev_a = create_event(category=cat_a, title='Event A')
    ev_b = create_event(category=cat_b, title='Event B')
    db.session.flush()
    data = serialize_categories_ical([parent.id], dummy_user, event_filter=true()).getvalue()
    by_title = {str(v.get('summary')): _category_values(v) for v in _vevents(data)}
    assert ev_a.title in by_title
    assert ev_b.title in by_title
    assert any('Seminars' in v for v in by_title[ev_a.title])
    assert not any('Colloquia' in v for v in by_title[ev_a.title])
    assert any('Colloquia' in v for v in by_title[ev_b.title])
    assert not any('Seminars' in v for v in by_title[ev_b.title])
