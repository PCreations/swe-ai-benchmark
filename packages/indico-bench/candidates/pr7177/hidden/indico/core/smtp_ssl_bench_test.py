# Hidden bench tests for the SMTP_USE_SSL config option.

import smtplib

from indico.core.config import IndicoConfig, config
from indico.vendor.django_mail import get_connection
from indico.web.flask.app import configure_emails


SMTP_BACKEND = 'indico.vendor.django_mail.backends.smtp.EmailBackend'


def _make_connection(app, **overrides):
    """Apply the Indico config (with overrides) to the app's email settings and build an SMTP backend."""
    old_indico = app.config['INDICO']
    data = dict(old_indico) | overrides
    saved = {k: v for k, v in app.config.items() if k.startswith('EMAIL_')}
    try:
        # some implementations may read the indico config directly from the backend
        app.config['INDICO'] = data
        configure_emails(app, IndicoConfig(data))
        return get_connection(SMTP_BACKEND)
    finally:
        app.config['INDICO'] = old_indico
        app.config.update(saved)


def test_smtp_use_ssl_defaults_to_false():
    assert getattr(config, 'SMTP_USE_SSL', None) is False


def test_smtp_use_ssl_default_does_not_use_ssl(app):
    conn = _make_connection(app)
    assert not conn.use_ssl
    assert conn.connection_class is smtplib.SMTP


def test_smtp_use_ssl_enables_ssl_connection(app):
    conn = _make_connection(app, SMTP_USE_SSL=True, SMTP_USE_TLS=False)
    assert conn.use_ssl
    assert not conn.use_tls
    assert conn.connection_class is smtplib.SMTP_SSL


def test_smtp_use_tls_still_uses_starttls(app):
    conn = _make_connection(app, SMTP_USE_SSL=False, SMTP_USE_TLS=True)
    assert conn.use_tls
    assert not conn.use_ssl
    assert conn.connection_class is smtplib.SMTP
