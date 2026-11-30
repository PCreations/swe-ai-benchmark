import os
from pathlib import Path

from click.testing import CliRunner

from indico.cli.i18n import cli


PO_HEADER = '''msgid ""
msgstr ""
"Project-Id-Version: Indico\\n"
"Language: fr_FR\\n"
"MIME-Version: 1.0\\n"
"Content-Type: text/plain; charset=utf-8\\n"
"Content-Transfer-Encoding: 8bit\\n"
"Plural-Forms: nplurals=2; plural=(n > 1);\\n"

'''


def _run_check(tmp_path, entries):
    po_dir = tmp_path / 'indico' / 'translations' / 'fr_FR' / 'LC_MESSAGES'
    po_dir.mkdir(parents=True)
    body = ''.join(f'msgid "{orig}"\nmsgstr "{trans}"\n\n' for orig, trans in entries)
    (po_dir / 'messages.po').write_text(PO_HEADER + body, encoding='utf-8')
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        # Invoke the subcommand itself: the `cli` group callback chdirs to the
        # indico package root, which would ignore our temporary translations.
        command = cli.get_command(None, 'check-format-strings')
        return CliRunner().invoke(command, [])
    finally:
        os.chdir(cwd)


def test_check_format_strings_valid(tmp_path):
    result = _run_check(tmp_path, [
        ('Hello {}', 'Bonjour {}'),
        ('Hello {name}', 'Bonjour {name}'),
        ('Hello %(name)s', 'Bonjour %(name)s'),
    ])
    assert result.exit_code == 0, result.output
    assert 'No issues found' in result.output


def test_check_format_strings_named_brace_removed(tmp_path):
    result = _run_check(tmp_path, [('Hello {name}', 'Bonjour')])
    assert result.exit_code != 0
    assert 'No issues found' not in result.output


def test_check_format_strings_empty_braces_removed(tmp_path):
    result = _run_check(tmp_path, [('Hello {}', 'Bonjour')])
    assert result.exit_code != 0, result.output
    assert 'No issues found' not in result.output


def test_check_format_strings_percent_placeholder_removed(tmp_path):
    result = _run_check(tmp_path, [('Hello %(name)s', 'Bonjour')])
    assert result.exit_code != 0, result.output
    assert 'No issues found' not in result.output
