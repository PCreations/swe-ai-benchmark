"""One empty PostgreSQL database per run (and per oracle run) on the compose server, reached by Unix socket."""
import subprocess

from .config import PG_ADMIN, pg_uri


def _psql(sql, db_uri=PG_ADMIN):
    subprocess.run(['psql', db_uri, '-qXv', 'ON_ERROR_STOP=1', '-c', sql], check=True, capture_output=True, text=True)


def create_db(name):
    drop_db(name)
    _psql(f'CREATE DATABASE "{name}"')
    _psql('CREATE EXTENSION unaccent; CREATE EXTENSION pg_trgm;', pg_uri(name))  # as in Indico's CI
    return pg_uri(name)


def drop_db(name):
    _psql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
