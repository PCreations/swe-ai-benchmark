"""Fixed paths and constants of the Indico bench. Everything here is the same for every arm."""
import os
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent  # packages/indico-bench
# Where sessions run. Visible to the agent: its own workspace, its config dir, its HOME, the PostgreSQL socket.
BENCH_ROOT = Path(os.environ.get('BENCH_ROOT', '/srv/bench'))
# Run outputs, mining, oracle work dirs. Never visible to the agent (denied to Read tools and to the Bash sandbox).
DATA = Path(os.environ.get('BENCH_DATA', '/home/user/bench-data'))
# Full clone of indico/indico, with its history. Never visible to the agent.
INDICO = Path(os.environ.get('INDICO_CLONE', '/home/user/work/indico'))
PIN = '36d2cd47f7817bbd67b68e712085b71698fb5ab2'  # indico master, 2026-11-27, pinned on 2026-11-30

PG_SOCKET_DIR = BENCH_ROOT / 'pgsock'
PG_ADMIN = f'postgresql://bench:bench@/postgres?host={PG_SOCKET_DIR}'


def pg_uri(db):
    return f'postgresql://bench:bench@/{db}?host={PG_SOCKET_DIR}'


MODEL = 'claude-sonnet-5-5'
EFFORT = 'medium'
ALLOWED_MODELS = ('claude-sonnet-5-5', 'claude-opus-5-5')
TOOLS = ('Read', 'Grep', 'Glob', 'Edit', 'Write', 'Bash', 'Task')  # no WebFetch, no WebSearch, no MCP

# Paths no tool of the agent may read (permissions for Read/Grep/Glob/Edit/Write, sandbox for Bash).
# /tmp needs no entry: each session has a private /tmp (session.PRIVATE_TMP).
DENIED_PATHS = ('/home', '/root', '/run', '/var/run', '/opt/claude-code', '/etc/claude-code')
