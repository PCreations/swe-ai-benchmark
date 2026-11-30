# Hidden bench tests: literal text in locale date patterns must not be altered by format_skeleton.

from datetime import date

from indico.util.date_time import format_skeleton


def test_format_skeleton_portuguese_day_month():
    result = format_skeleton(date(2025, 6, 30), 'ddMMM', 'pt_BR')
    assert 'dde' not in result
    assert '30' in result
    assert ' de ' in result
    assert 'jun' in result.lower()


def test_format_skeleton_portuguese_long_date():
    result = format_skeleton(date(2025, 6, 30), 'EEEEdMMMM', 'pt_BR')
    assert 'dde' not in result
    assert '30 de junho' in result.lower()


def test_format_skeleton_widths_still_adjusted():
    # existing behaviour: the requested field widths are kept
    assert format_skeleton(date(2025, 6, 3), 'ddMMM', 'en_GB') == '03 Jun'
