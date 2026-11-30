from indico.modules.events.cloning import EventCloner
from indico.modules.events.features.util import set_feature_enabled
from indico.modules.events.registration.models.tags import RegistrationTag


pytest_plugins = 'indico.modules.events.registration.testing.fixtures'


def _clone_everything(old_event, new_event):
    # select every cloning option offered to the user, like ticking all boxes in the clone dialog
    selected = {c.name for c in EventCloner.get_cloners(old_event)
                if not c.is_internal and c.is_visible and c.is_available}
    assert {'registration_forms', 'registrations'} <= selected
    EventCloner.run_cloners(old_event, new_event, selected)


def test_registration_tags_carried_over_on_clone(db, dummy_event, dummy_regform, dummy_reg, create_event):
    set_feature_enabled(dummy_event, 'registration', True)
    foo = RegistrationTag(title='Foo', color='b33f69', event=dummy_event)
    bar = RegistrationTag(title='Bar', color='0a7c6f', event=dummy_event)
    db.session.flush()

    copied_event = create_event()
    _clone_everything(dummy_event, copied_event)
    db.session.flush()

    copied_tags = list(copied_event.registration_tags)
    assert {(t.title, t.color) for t in copied_tags} == {('Foo', 'b33f69'), ('Bar', '0a7c6f')}
    assert not ({foo, bar} & set(copied_tags))
    assert all(t.event == copied_event for t in copied_tags)
    # the original event keeps its own tags
    assert {t.title for t in dummy_event.registration_tags} == {'Foo', 'Bar'}


def test_cloned_registrations_do_not_reference_source_event_tags(db, dummy_event, dummy_regform, dummy_reg,
                                                                 create_event):
    set_feature_enabled(dummy_event, 'registration', True)
    tag = RegistrationTag(title='Foo', color='b33f69', event=dummy_event)
    dummy_reg.tags = {tag}
    db.session.flush()

    copied_event = create_event()
    _clone_everything(dummy_event, copied_event)
    db.session.flush()

    copied_registration = copied_event.registrations.one()
    assert tag not in copied_registration.tags
    assert all(t.event == copied_event for t in copied_registration.tags)
    assert dummy_reg.tags == {tag}
