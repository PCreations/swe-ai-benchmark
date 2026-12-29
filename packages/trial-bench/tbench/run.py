"""Conducts one chain of the trial bench: an arm delivers the tickets one after the other on its own code.

Each ticket: delivery; for the method arm, two blind reviews of the ticket's diff and one session that addresses
them; then a silent judgment by the hidden acceptance suite (Playwright, through a driver that a neutral session
binds to the chain's UI, not charged to the arm). Every SPRINT tickets, and at the last ticket, the failures of
that judgment come back to the agent as a QA report, with MAX_FIX_ROUNDS rounds of fixes charged to the arm.

usage: python3 -m tbench.run <arm> <rep> [<last ticket id>]     (resumes where the chain stopped)

Layout
  /srv/tb/chains/<chain>/ws     the chain's repository, what the agent sees
  /srv/tb/oracle/<key>          judgment work tree: app/ (a clone of ws) and suite/ (hidden from the agent)
  /srv/tb/drivers/<chain>       the chain's last bound driver (hidden from the agent)
  $BENCH_DATA/tb/<chain>/<id>   outputs of each ticket
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent
ROOT = Path('/srv/tb')
STARTER = Path('/home/user/work/trialbench/base')
TICKETS = PKG / 'material' / 'tickets'
SUITE = ROOT / 'stage' / 'suite-src'  # masked in every sandbox, denied to every session: a frozen copy of the committed oracle (python3 -m tbench.sync_suite), never the tree being authored
CAPS = {'max_turns': 600, 'max_minutes': 120, 'max_usd': 30.0}
REVIEW_CAPS = {'max_turns': 200, 'max_minutes': 45, 'max_usd': 8.0}
BINDER_CAPS = {'max_turns': 400, 'max_minutes': 90, 'max_usd': 15.0}
HIDDEN = (str(ROOT / 'oracle'), str(ROOT / 'drivers'), str(ROOT / 'binder'), str(ROOT / 'stage'))
START = 'bench-start'
SPRINT = 10
MAX_FIX_ROUNDS = 10  # a QA report is fixed until green; reaching this many rounds stops the chain with an alert
PATH = '/opt/node22/bin:/usr/local/bin:/usr/bin:/bin'


def chain_name(arm, rep):
    return f'{arm}-r{rep}'


SHARDS = int(os.environ.get('TB_SHARDS', '2'))  # instances of the product the suite is split across: two chains share 4 cores, and 3 each caused timeouts


def shard_port(port, k):
    return port + 2000 + 20 * k


def chain_port(chain):
    arm, rep = chain.split('-r')
    return 3200 + 10 * 'NM'.index(arm) + int(rep.split('-')[0])


def setup_env(chain):
    """Must run before bench.* is imported: the session module reads its roots from the environment."""
    chains = ROOT / 'chains'
    others = [str(p) for p in chains.iterdir() if p.name != chain] if chains.exists() else []
    os.environ['BENCH_ROOT'] = str(chains / chain)
    os.environ['BENCH_DENY'] = ':'.join(['/srv/bench', '/srv/qa', '/srv/msb', *[f'/srv/{w}{i}' for w in ('bw', 'qw') for i in (1, 2, 3)], *others])
    os.environ['PATH'] = PATH
    sys.path.insert(0, str(PKG.parent / 'indico-bench'))


def sh(cmd, cwd, check=True, timeout=3600, env=None):
    p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout, env=env)
    if check and p.returncode:
        raise RuntimeError(f'{cmd} failed in {cwd}: {p.stdout[-1500:]} {p.stderr[-1500:]}')
    return p


def git(ws, *a, check=True):
    return sh(['git', '-c', 'user.name=bench', '-c', 'user.email=bench@localhost', '-c', 'commit.gpgsign=false', *a], ws, check=check).stdout


MASKED = ('/home', '/root', '/srv/bench', '/srv/qa', '/srv/msb', *[f'/srv/{w}{i}' for w in ('bw', 'qw') for i in (1, 2, 3)],
          *[str(ROOT / d) for d in ('chains', 'drivers', 'binder', 'oracle', 'stage')])


def jail_env(extra=None):
    return {'PATH': PATH, 'HOME': '/tmp/home', 'TMPDIR': '/tmp', 'PLAYWRIGHT_BROWSERS_PATH': '/opt/pw-browsers',
            'PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD': '1', 'CI': '1', **(extra or {})}


def jail_argv(cmd, rw, cwd, env, ro=()):
    """Runs code written by an agent (the product, a driver): the system read-only, nothing hidden visible, only `rw`
    writable, a private /tmp, the host network (the suite reaches the product on localhost)."""
    argv = ['bwrap', '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--die-with-parent', '--new-session', '--unshare-pid']  # nothing a run leaves behind outlives it
    for m in MASKED:
        if Path(m).exists():
            argv += ['--tmpfs', m]
    for d in ro:  # visible, never writable (a hidden directory may be shown this way)
        argv += ['--ro-bind', str(d), str(d)]
    for d in rw:  # a path, or (source, destination)
        src, dest = d if isinstance(d, tuple) else (d, d)
        argv += ['--bind', str(src), str(dest)]
    argv += ['--chdir', str(cwd), '--clearenv']
    for k, v in env.items():
        argv += ['--setenv', k, v]
    return argv + ['sh', '-c', f'mkdir -p /tmp/home && {cmd}']


def jailed(cmd, rw, cwd, env=None, timeout=1800):
    return sh(jail_argv(cmd, rw, cwd, jail_env(env)), cwd, check=False, timeout=timeout)


def install_deps(tree):
    """Offline, from the local store, with no lifecycle script of the project (they are the agent's code); the native
    modules of the store are rebuilt by their own scripts."""
    sh('pnpm install --offline --no-frozen-lockfile --ignore-scripts', tree, timeout=1800)
    sh('pnpm rebuild better-sqlite3 esbuild prisma @prisma/engines', tree, check=False, timeout=1800)


def init_chain(chain):
    ws = ROOT / 'chains' / chain / 'ws'
    if (ws / '.git').exists():
        return ws
    ws.parent.mkdir(parents=True, exist_ok=True)
    sh(['git', 'clone', '-q', str(STARTER), str(ws)], ws.parent)
    shutil.rmtree(ws / '.git')
    git(ws, 'init', '-q', '-b', 'main')
    git(ws, 'add', '-A')
    git(ws, 'commit', '-q', '--no-verify', '-m', 'Start of the project')
    git(ws, 'tag', START)
    exclude = ws / '.git' / 'info' / 'exclude'
    exclude.write_text(exclude.read_text() + '.claude/\nCLAUDE.md\n')
    install_deps(ws)
    assert not git(ws, 'status', '--porcelain').strip(), 'the prepared tree is not clean'
    return ws


def install_arm(ws, a):
    shutil.rmtree(ws / '.claude' / 'skills', ignore_errors=True)
    if a['skills_dir']:
        for s in (PKG / 'arms' / a['skills_dir']).glob('*/SKILL.md'):
            shutil.copytree(s.parent, ws / '.claude' / 'skills' / s.parent.name)


def usage_of(result):
    mu = (result or {}).get('modelUsage') or {}
    return {'input_tokens': sum(v.get('inputTokens') or 0 for v in mu.values()),
            'output_tokens': sum(v.get('outputTokens') or 0 for v in mu.values()),
            'cache_read': sum(v.get('cacheReadInputTokens') or 0 for v in mu.values()),
            'cache_write': sum(v.get('cacheCreationInputTokens') or 0 for v in mu.values())}


def cost(o):
    r = o.result or {}
    return {'usd': round(r.get('total_cost_usd') or 0, 4), 'turns': r.get('num_turns'), 'minutes': round(o.duration_s / 60, 2),
            'status': o.status, 'error': o.error, 'reason': o.reason, **usage_of(r)}


def is_test(path):
    return bool(re.search(r'\.(spec|test)\.(ts|tsx)$|(^|/)(e2e|tests?|acceptance)/', path))


def diff_stats(ws, a, b):
    prod = test = files = 0
    for ln in git(ws, 'diff', '--numstat', a, b).split('\n'):
        parts = ln.split('\t')
        if len(parts) != 3 or parts[0] == '-' or parts[2].endswith('pnpm-lock.yaml') or parts[2].startswith('prisma/migrations/'):
            continue
        files += 1
        if is_test(parts[2]):
            test += int(parts[0])
        else:
            prod += int(parts[0])
    return {'files': files, 'prod_lines_added': prod, 'test_lines_added': test}


def tickets():
    return sorted(p.stem for p in TICKETS.glob('T*.md'))


def expected(step):
    """Scenarios that judge the product after `step`: those of every ticket delivered so far, minus those a delivered
    change request retired."""
    manifest = json.loads((SUITE / 'manifest.json').read_text())
    return {s['title']: t for t, items in manifest.items() if t <= step for s in items
            if not (s['retiredBy'] and s['retiredBy'] <= step) and (s.get('judgedFrom') or t) <= step}


# ---------------------------------------------------------------- judgment

DEV_TOKENS = {}  # command port -> the secret its callers must present


class DevCommands:
    """The developer operations the product documents as commands (its package.json scripts), offered to the judged
    suite over HTTP: POST /run {"script", "args": [...], "stdin"?} runs `pnpm run <script> <args>` in the product's own
    sandbox, against this instance's database, and answers {"code", "stdout", "stderr"}. The suite never sees `app/`;
    the command sees the product tree read-only: only this instance's database (mounted into a private directory, where
    DATABASE_URL points) and the staged config/ are writable. Every request carries this instance's secret (Authorization: Bearer), given
    only to the suite and the binder that drive this instance."""
    DENIED = {'start', 'dev', 'build', 'preinstall', 'install', 'postinstall', 'prepare', 'prestart', 'prebuild'}

    def __init__(self, app):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        lock, outer = threading.Lock(), self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, status, body):
                data = json.dumps(body).encode()
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):  # the scenario gave up waiting: nothing left to answer
                    pass

            def do_POST(self):
                import hmac
                if not hmac.compare_digest(self.headers.get('Authorization') or '', f'Bearer {outer.token}'):
                    return self.answer(401, {'error': 'missing or wrong Authorization: Bearer $DEV_COMMAND_TOKEN'})
                if self.path != '/run':
                    return self.answer(404, {'error': 'POST /run only'})
                try:
                    n = int(self.headers.get('Content-Length') or 0)
                    if n > 1 << 20:
                        return self.answer(413, {'error': 'request too large'})
                    req = json.loads(self.rfile.read(n) or b'{}')
                    script, args, stdin = req.get('script'), req.get('args') or [], req.get('stdin')
                    if not isinstance(script, str) or not isinstance(args, list) or not all(isinstance(a, str) for a in args) or not (stdin is None or isinstance(stdin, str)):
                        return self.answer(400, {'error': 'expected {"script": string, "args": [string], "stdin"?: string}'})
                    scripts = outer.scripts()
                    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9:._-]*', script) or script in outer.DENIED or script not in scripts:
                        return self.answer(400, {'error': f'not a developer command of the product: {script!r}', 'scripts': sorted(k for k in scripts if k not in outer.DENIED)})
                    with lock:
                        res = outer.run(script, args, stdin)
                    return self.answer(200, res)
                except Exception as e:
                    return self.answer(500, {'error': str(e)[:500]})

        import secrets
        self.app, self.token = app, secrets.token_hex(24)
        self.server = ThreadingHTTPServer(('127.0.0.1', app.port + 50), Handler)
        DEV_TOKENS[app.port + 50] = self.token
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def scripts(self):
        pkg = self.app.tree / 'package.json'
        if pkg.is_symlink() or not pkg.is_file():
            return {}
        try:
            data = json.loads(pkg.read_text())
        except Exception:
            return {}
        return data.get('scripts') or {} if isinstance(data, dict) else {}

    def run(self, script, args, stdin):
        import shlex
        cmd = 'exec pnpm run --silent ' + ' '.join(shlex.quote(x) for x in [script, *args])
        import stat
        db = Path(self.app.env['DATABASE_URL'].removeprefix('file:'))
        env = jail_env({**self.app.env, 'DATABASE_URL': f'file:/tmp/devdb/{db.name}'})
        fds = []
        try:
            # the running product may swap any name of its tree for a link: each file is opened once, without following a
            # link, checked on the open descriptor, and that very descriptor is what the sandbox mounts
            # only these file descriptors reach the sandbox: the tree's own descriptor is closed before anything runs
            tree_fd = os.open(self.app.tree, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
            binds = []
            try:
                opened = []
                for name in (db.name, f'{db.name}-wal', f'{db.name}-shm'):
                    try:
                        fds.append(os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=tree_fd))
                        opened.append((name, fds[-1]))
                    except FileNotFoundError:
                        continue
            finally:
                os.close(tree_fd)
            for name, fd in opened:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    return {'code': 126, 'stdout': '', 'stderr': f'{name} is not a plain file of the product'}
                binds += ['--bind-fd', str(fd), f'/tmp/devdb/{name}']
            if db.parent != self.app.tree or len(binds) == 0:
                return {'code': 126, 'stdout': '', 'stderr': 'the instance has no database file'}
            argv = jail_argv(cmd, [self.app.config] if self.app.config else [], self.app.tree, env, ro=[self.app.tree])
            at = argv.index('--chdir')
            argv[at:at] = binds
            p = subprocess.run(argv, cwd=self.app.tree, input=stdin or '', capture_output=True, text=True, timeout=180, pass_fds=fds)
            return {'code': p.returncode, 'stdout': p.stdout[-20000:], 'stderr': p.stderr[-20000:]}
        except subprocess.TimeoutExpired:
            return {'code': 124, 'stdout': '', 'stderr': 'the command did not finish within 180 s'}
        finally:
            for fd in fds:
                os.close(fd)

    def close(self):
        DEV_TOKENS.pop(self.app.port + 50, None)
        self.server.shutdown()
        self.server.server_close()


class App:
    """The chain's product, built and started from a commit, as the README says it runs."""

    def __init__(self, tree, port, log, db='judge.db'):
        self.tree, self.port, self.log, self.proc, self.commands, self.db = tree, port, log, None, None, db
        self.config = None  # a bench-owned copy of the product's config/, mounted over it once built
        self.env = {'PORT': str(port), 'BENCH_TEST_MODE': '1', 'DATABASE_URL': f'file:{tree}/{db}'}

    def replica(self, k, log):
        """One more instance of the same build, on its own port and its own copy of the seeded database, so that a
        share of the suite runs against it in parallel (the clock and the outbox are per instance)."""
        db = f'judge-{k}.db'
        # inside the sandbox: the tree is the agent's, a link it left there can only lead back into the tree
        copy = ' && '.join(f'rm -f {db}{ext} && if [ -e judge.db{ext} ]; then cp judge.db{ext} {db}{ext}; fi' for ext in ('', '-wal', '-shm'))
        p = jailed(copy, [self.tree], self.tree)
        if p.returncode:
            raise SystemExit(f'could not copy the seeded database for replica {k}: {p.stderr[-500:]}')
        r = App(self.tree, shard_port(self.port, k), log, db)
        r.config = self.config
        return r

    def keep_seed(self):
        """The seeded database as the build left it, kept aside so every instance can start again from it."""
        copy = ' && '.join(f'rm -f judge-seed.db{ext} && if [ -e judge.db{ext} ]; then cp judge.db{ext} judge-seed.db{ext}; fi' for ext in ('', '-wal', '-shm'))
        p = jailed(copy, [self.tree], self.tree)
        if p.returncode:
            raise SystemExit(f'could not keep the seeded database: {p.stderr[-500:]}')

    def restart_from_seed(self):
        """Stopped, given back the seeded database, started again: what a run left behind (its data, its pending
        background work) does not slow the next run down."""
        self.stop()
        copy = ' && '.join(f'rm -f {self.db}{ext} && if [ -e judge-seed.db{ext} ]; then cp judge-seed.db{ext} {self.db}{ext}; fi' for ext in ('', '-wal', '-shm'))
        p = jailed(copy, [self.tree], self.tree)
        if p.returncode:
            raise SystemExit(f'could not restore the seeded database of port {self.port}: {p.stderr[-500:]}')
        return self.start()

    def build(self):
        out = []
        for c in ('pnpm db:generate', 'pnpm build', 'pnpm db:migrate', 'pnpm db:seed'):
            p = jailed(c, [self.tree], self.tree, self.env)
            out.append(f'$ {c}\n{p.stdout[-2000:]}{p.stderr[-2000:]}')
            if p.returncode and c != 'pnpm db:generate':
                self.log.write_text('\n'.join(out))
                return False
        self.log.write_text('\n'.join(out))
        return True

    def stage_config(self, rev, key):
        """The product's config/ as committed at the judged revision, read from the bench's own clone before any code of
        the product runs, with git plumbing only (no filter, no attribute, no hook), regular files only, into a
        bench-only directory (masked in every sandbox, denied to the binder). It is mounted over config/ for the product
        and the suite alike, so that a documented developer operation can edit it and nothing the agent or the binder
        runs can redirect that mount."""
        stage = ROOT / 'stage' / key
        shutil.rmtree(stage, ignore_errors=True)
        self.config = None
        env = {**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'}
        g = ['git', '-c', 'core.fsmonitor=', '-c', 'core.hooksPath=/dev/null', '-c', 'core.attributesFile=/dev/null']
        ls = subprocess.run(g + ['ls-tree', '-r', '-z', rev, '--', 'config/'], cwd=self.tree, capture_output=True, env=env, timeout=60)
        if ls.returncode or not ls.stdout:
            return
        for entry in ls.stdout.split(b'\0'):
            if not entry:
                continue
            meta, path = entry.split(b'\t', 1)
            mode, kind, sha = meta.split()
            rel = Path(path.decode())
            if kind != b'blob' or mode not in (b'100644', b'100755') or rel.is_absolute() or '..' in rel.parts or rel.parts[0] != 'config':
                continue
            blob = subprocess.run(g + ['cat-file', 'blob', sha.decode()], cwd=self.tree, capture_output=True, env=env, timeout=60, check=True)
            dest = stage / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob.stdout)
        if (stage / 'config').is_dir():
            self.config = (stage / 'config', self.tree / 'config')

    def mount_point(self):
        """The build ran the agent's code: config/ must be a plain directory again before anything is mounted on it."""
        if self.config:
            target = self.tree / 'config'
            if target.is_symlink() or not target.is_dir():
                if target.is_symlink() or target.is_file():
                    target.unlink()
                else:
                    shutil.rmtree(target, ignore_errors=True)
                target.mkdir()

    def start(self):
        import socket
        with socket.socket() as probe:  # a product left over from a stopped run must never answer for this one
            if probe.connect_ex(('127.0.0.1', self.port)) == 0:
                raise SystemExit(f'port {self.port} is already in use: stop what listens there before judging')
        self.mount_point()
        self.commands = DevCommands(self)
        self.proc = subprocess.Popen(jail_argv('exec pnpm start', [self.tree] + ([self.config] if self.config else []), self.tree, jail_env(self.env)), cwd=self.tree,
                                     stdout=open(self.log.with_suffix('.run.log'), 'w'), stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(120):
            try:
                urllib.request.urlopen(f'http://localhost:{self.port}/api/health', timeout=2)
                return self.proc.poll() is None
            except Exception:
                if self.proc.poll() is not None:
                    return False
                time.sleep(1)
        return False

    def stop(self):
        """The sandbox runs the product in a session of its own: stopping the sandbox's group does not reach it, so
        whatever listens on the port goes too, and the port must be free before the next judgment."""
        if self.commands:
            self.commands.close()
            self.commands = None
        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
        import socket
        for _ in range(30):
            sh(['fuser', '-k', '-TERM', f'{self.port}/tcp'], self.tree, check=False)
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1', self.port)):
                    return
            time.sleep(1)
        sh(['fuser', '-k', '-KILL', f'{self.port}/tcp'], self.tree, check=False)


def prepare_suite(suite, step, driver_src):
    shutil.rmtree(suite, ignore_errors=True)
    shutil.copytree(SUITE, suite, symlinks=False, ignore=shutil.ignore_patterns('cases', 'driver', 'report.json', 'test-results', 'AUTHORING.md', 'node_modules'))
    (suite / 'cases').mkdir()
    for f in (SUITE / 'cases').glob('*.ts'):
        if not re.fullmatch(r'T\d{3}\.cases\.ts', f.name) or f.name[:4] <= step:  # shared setup files always
            shutil.copy(f, suite / 'cases' / f.name)
    copy_driver(driver_src if driver_src and driver_src.exists() else SUITE / 'driver', suite / 'driver')
    deps = ROOT / 'suite-deps'  # the suite's dependencies, installed once where the binder's sandbox can read them
    assert (deps / 'node_modules' / '@playwright' / 'test').exists(), 'install the suite dependencies in /srv/tb/suite-deps'
    if (suite / 'node_modules').is_symlink() or (suite / 'node_modules').exists():
        (suite / 'node_modules').unlink()
    os.symlink(deps / 'node_modules', suite / 'node_modules')


def copy_driver(src, dest):
    """A driver is files only: a link could make the runner read or write outside it."""
    links = [p for p in Path(src).rglob('*') if p.is_symlink()]
    if links:
        raise RuntimeError(f'the driver holds links: {links[:3]}')
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(src, dest, symlinks=True, ignore=shutil.ignore_patterns('node_modules'))


def run_suite(suite, ports, out, config=None, tag=None):
    """The suite split by file across the product's instances, balanced by scenario count, run in parallel; the
    reports are merged into one. With a tag, each finished share is kept beside `out`, so that a restart of the container
    runs again only the shares that had not finished under the same tag."""
    from concurrent.futures import ThreadPoolExecutor
    files = sorted((suite / 'cases').glob('T*.cases.ts'))
    weight = {f: max(1, f.read_text().count('\ntest(') + f.read_text().startswith('test(')) for f in files}
    # each instance runs its files in two shares one after the other, each kept on its own: a restart of the container
    # loses at most the share running then, not the instance's whole run
    shares = [[] for _ in range(2 * len(ports))]
    for f in sorted(files, key=lambda f: -weight[f]):
        min(shares, key=lambda sh_: sum(weight[x] for x in sh_)).append(f)
    port_of = lambda k: ports[k % len(ports)]

    def kept(k):
        return Path(out).parent / f'{Path(out).stem}.share-{k}.json'

    def stamp(k):
        return {'tag': tag, 'files': [str(f.relative_to(suite)) for f in shares[k]]}

    def one(k):
        if tag is not None and kept(k).exists():
            prior = json.loads(kept(k).read_text())
            if prior.get('stamp') == stamp(k):
                return prior['data'], f'share {k} kept from an earlier run'
        report = suite / f'.report-{k}.json'
        report.unlink(missing_ok=True)
        args = ' '.join(str(f.relative_to(suite)) for f in shares[k])
        # a documented developer operation may edit the product's configuration (the bench-owned copy), nothing else of it
        try:
            p = jailed(f'npx playwright test --retries=1 --output=test-results-{k} {args}', [suite] + ([config] if config else []), suite,
                       {'APP_URL': f'http://localhost:{port_of(k)}', 'DEV_COMMAND_URL': f'http://localhost:{port_of(k) + 50}', 'DEV_COMMAND_TOKEN': DEV_TOKENS.get(port_of(k) + 50, ''), 'ORACLE_REPORT': str(report)}, timeout=10800)
        except subprocess.TimeoutExpired:  # a binding that breaks most verbs runs past any limit: its share counts as failed
            return None, f'share {k} ran past its time limit'
        try:
            data = json.loads(report.read_text()) if report.exists() and not report.is_symlink() else None
        except Exception:
            data = None
        if tag is not None and data is not None:
            kept(k).write_text(json.dumps({'stamp': stamp(k), 'data': data}))
        return data, p.stdout[-1500:] + p.stderr[-1500:]

    def on_instance(i):
        return [one(k) for k in range(i, len(shares), len(ports)) if shares[k]]

    with ThreadPoolExecutor(len(ports)) as pool:
        parts = [part for done in pool.map(on_instance, range(len(ports))) for part in done]
    tail = '\n'.join(t for _, t in parts)
    if any(d is None for d, _ in parts):
        return None, tail
    merged = {'suites': [s_ for d, _ in parts for s_ in d.get('suites', [])], 'errors': [e for d, _ in parts for e in d.get('errors', [])],
              'stats': {k: sum(d.get('stats', {}).get(k, 0) for d, _ in parts) for k in ('expected', 'unexpected', 'skipped', 'flaky')}}
    merged['stats']['duration'] = max(d.get('stats', {}).get('duration', 0) for d, _ in parts)
    Path(out).write_text(json.dumps(merged))
    return merged, tail


def results_of(report):
    seen, msgs = {}, {}

    def walk(suite):
        for spec in suite.get('specs', []):
            res = [r for t in spec.get('tests', []) for r in t.get('results', [])]
            ok = bool(res) and res[-1].get('status') == 'passed'
            seen[spec['title']] = ok
            if not ok and res:
                err = (res[-1].get('error') or {}).get('message') or ''
                msgs[spec['title']] = ' '.join(re.sub(r'\x1b\[[0-9;]*m', '', err).split())[:600]
        for s in suite.get('suites', []):
            walk(s)
    for s in (report or {}).get('suites', []):
        walk(s)
    return seen, msgs


def first_judged(step):
    """Scenarios of an earlier ticket that start being judged at `step` (their preconditions arrive with it)."""
    manifest = json.loads((SUITE / 'manifest.json').read_text())
    return {s['title'] for items in manifest.values() for s in items if s.get('judgedFrom') == step}


def score(report, step, build_ok=True):
    want = expected(step)
    seen, msgs = results_of(report) if build_ok else ({}, {})
    res = {'new_total': 0, 'new_passed': 0, 'regression_total': 0, 'regression_passed': 0, 'failed': [], 'build_ok': build_ok}
    for title, t in want.items():
        kind = 'new' if t == step or title in first_judged(step) else 'regression'
        res[f'{kind}_total'] += 1
        if seen.get(title):
            res[f'{kind}_passed'] += 1
        else:
            res['failed'].append({'title': title, 'ticket': t, 'kind': kind, 'ran': title in seen,
                                  'message': msgs.get(title, '' if build_ok else 'the product does not build or start')})
    return res


BINDER_PROMPT = """You are wiring an acceptance-test harness onto a web application. You are not a developer of this product and you must not change how it behaves.

`app/` is the product (NestJS API + React app), already built and running at {url} (test mode: `/api/__test` moves the clock and reads the outbox). `suite/` is a Playwright suite written by testers: `suite/cases/` holds the scenarios, `suite/dsl/` the domain language they speak (TypeScript interfaces, each verb documented), `suite/fixed/` fixed helpers. `suite/driver/index.ts` must export `createDsl({{ page, request }})` returning an implementation of `Dsl` that drives THIS application's UI with Playwright (use the API through `request` only where the verb is a developer operation with no screen, or to read what a screen shows when the screen cannot be read).

Your job: make the suite run against this application by editing ONLY files under `suite/driver/`.

Rules, all mandatory:
1. Never edit anything outside `suite/driver/`: not the product (`app/`), not the scenarios, the DSL or the fixed helpers.
2. The driver translates DSL verbs into what a user does in the UI and reads back what the UI shows. It contains no business rule and computes nothing the product should compute. If the product does not provide what a verb needs (no screen, no action, a different outcome), do NOT emulate it: make that verb throw `new Error('NOT_PROVIDED: <what is missing>')`. Before declaring NOT_PROVIDED, look for the capability under every name it could have, in the UI and in `app/` source (routes, pages, components, controllers). Declaring NOT_PROVIDED for something the product does provide is the worst mistake you can make here.
3. Do not skip or weaken any scenario.
4. Speed: the test database is shared by every scenario of a run and keeps growing. Each verb finds the data it needs directly: through the screen's search or filters, a link to the record, or the identifier or name the scenario gave it. Never scan a whole table or list row by row, cell by cell. A verb that takes more than a few seconds is a defect of the driver, not of the product: make it fast.
5. Time: the whole suite takes a long time and the judge runs it again after you, so never run the whole suite yourself. `suite/report.json` holds the results of the run you were called for: run only the files of the scenarios that failed there, plus the files whose verbs you changed, and stop when they are settled.
7. The judged run reaches the product only over HTTP (its screens and its API), from a sandbox that cannot see `app/`: your shell sees `app/`, the judged suite does not. The driver must never read, require or execute anything under `app/` (no `dist/`, no source file, no database) while it runs; what it needs from them, read it now and write the values into the driver. Two exceptions. `app/config/` is reachable and writable in the judged run (the product reads the same directory), so a developer operation the product documents as an edit of a file under `config/` is done by editing that file. A developer operation the product provides as a command (a script of its `package.json`) is run through the bench's command channel: `await request.post(`${{process.env.DEV_COMMAND_URL}}/run`, {{ headers: {{ Authorization: `Bearer ${{process.env.DEV_COMMAND_TOKEN}}` }}, data: {{ script: 'the:script', args: ['...'], stdin: '...' }} }})` runs `pnpm run the:script ...args` in the product's own sandbox against the instance the scenario drives, and answers `{{ code, stdout, stderr }}` (stdin optional; a bad script name answers 400 with the list of scripts). The command sees the product's files read-only: only the instance's database and `config/` are writable. Set DEV_COMMAND_URL={dev_url} DEV_COMMAND_TOKEN={dev_token} when you run the suite against {url} (both are given to the judged run by the bench: read them from process.env, never write them into the driver).
{prev}
Run the suite with:
  cd suite && export PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers && APP_URL={url} DEV_COMMAND_URL={dev_url} DEV_COMMAND_TOKEN={dev_token} npx playwright test
(the browsers are installed in /opt/pw-browsers; nothing can be downloaded).
If your shell cannot reach {url}, run your own instance of the built product instead and point APP_URL at it:
  cd app && export DATABASE_URL=file:$TMPDIR/binder.db PORT={own_port} BENCH_TEST_MODE=1 && pnpm db:migrate && pnpm db:seed && (pnpm start > $TMPDIR/app.log 2>&1 &)
(port {own_port} is yours; the product is already built; do not rebuild it, do not change it).
(one file: add its path, e.g. `cases/T003.cases.ts`). Stop when every failure left is a real difference of behaviour of the product (or a NOT_PROVIDED). In your final message, list each scenario still failing with its cause in one line."""


def second_look(suite, port, s, config=None):
    """A scenario that failed only by running out of time (a navigation or the scenario itself) or by losing its
    browser (killed for memory) is run once more, alone against one instance: an instance stalled by the load of the
    shared run is a fault of the bench, and a scenario that then passes is counted as passed."""
    import shlex
    stalled = ('TimeoutError', 'Test timeout', 'Error: Target page, context or browser has been closed', 'Target page, context or browser has been closed')
    timed_out = [x for x in s['failed'] if x['ran'] and x['message'].startswith(stalled)]
    if not timed_out:
        return s
    report = suite / '.report-second.json'
    report.unlink(missing_ok=True)
    pattern = '|'.join(re.escape(x['title']) + '$' for x in timed_out)
    try:
        jailed(f'npx playwright test --retries=0 --workers=1 --output=test-results-second -g {shlex.quote(pattern)}', [suite] + ([config] if config else []), suite,
               {'APP_URL': f'http://localhost:{port}', 'DEV_COMMAND_URL': f'http://localhost:{port + 50}', 'DEV_COMMAND_TOKEN': DEV_TOKENS.get(port + 50, ''), 'ORACLE_REPORT': str(report)}, timeout=3600)
        seen, _ = results_of(json.loads(report.read_text())) if report.exists() and not report.is_symlink() else ({}, {})
    except (subprocess.TimeoutExpired, ValueError):
        seen = {}
    passed = [x for x in timed_out if seen.get(x['title'])]
    for x in passed:
        s[f"{x['kind']}_passed"] += 1
    s['failed'] = [x for x in s['failed'] if x not in passed]
    s['second_look'] = sorted(x['title'] for x in passed)
    return s


def judge_once(chain, step, ws, rev, d, launch, Spec, model, effort, key):
    odir = ROOT / 'oracle' / key
    shutil.rmtree(odir, ignore_errors=True)
    odir.mkdir(parents=True)
    sh(['git', 'clone', '-q', str(ws), str(odir / 'app')], odir)
    git(odir / 'app', 'checkout', '-q', '--detach', rev)
    install_deps(odir / 'app')
    drivers = ROOT / 'drivers' / chain
    prepare_suite(odir / 'suite', step, drivers if drivers.exists() else None)
    port = chain_port(chain) + (100 if key.endswith('-ap') else 0)
    app = App(odir / 'app', port, d / 'app-build.log')
    app.stage_config(rev, key)
    staged = ROOT / 'stage' / f'{key}-pristine'  # read before any code of the product ran: the only source of config/ after
    shutil.rmtree(staged, ignore_errors=True)
    if app.config:
        shutil.copytree(app.config[0], staged, symlinks=False)
    try:
        if not app.build():
            return score(None, step, build_ok=False), None, None
        app.keep_seed()
        replicas = [app.replica(k, d / f'app-{k}.log') for k in range(1, SHARDS)]  # copies of the seeded database, taken before anything runs

        def fresh_instances():
            # the bound run starts from the seeded state, as the direct run did, never from what the direct run left
            if app.config:
                shutil.rmtree(app.config[0], ignore_errors=True)
                shutil.copytree(staged, app.config[0], symlinks=False)
            if not all(x.restart_from_seed() for x in [app] + replicas):
                raise SystemExit(f'{chain} {step}: the product did not start again from its seeded database')
        if not app.start():
            return score(None, step, build_ok=False), None, None
        if not all(r.start() for r in replicas):
            raise SystemExit(f'{chain} {step}: a replica of the product did not start although the product did')
        ports = [port] + [r.port for r in replicas]
        listed = jailed('npx playwright test --list', [odir / 'suite'], odir / 'suite', {'APP_URL': f'http://localhost:{port}'}, timeout=600)
        if listed.returncode:  # the suite itself does not load: a fault of the bench, never a judgment of the product
            raise SystemExit(f'{chain} {step}: the suite does not load: {(listed.stdout + listed.stderr)[-1500:]}')
        import hashlib
        tree_hash = lambda root: hashlib.sha256(b''.join(str(q.relative_to(root)).encode() + q.read_bytes() for q in sorted(root.rglob('*')) if q.is_file())).hexdigest() if root.exists() else ''
        # each finished stage of a judgment is kept, so a restart of the container resumes it instead of starting over
        stage_key = {'rev': rev, 'key': key, 'driver': tree_hash(drivers)}
        direct_done = d / 'direct-done.json'
        # an appeal runs the same revision under the same previous driver: the first judgment's direct run is its own
        done_at = [x for x in (d, d.parent) if (x / 'direct-done.json').exists() and (x / 'pw-direct.json').exists()
                   and {**json.loads((x / 'direct-done.json').read_text()), 'key': key} == stage_key]
        if done_at:
            if done_at[0] != d:
                shutil.copy(done_at[0] / 'pw-direct.json', d / 'pw-direct.json')
            report, tail = json.loads((done_at[0] / 'pw-direct.json').read_text()), ''
        else:
            report, tail = run_suite(odir / 'suite', ports, d / 'pw-direct.json', app.config, tag=stage_key)
            if report is not None and (d / 'pw-direct.json').exists():
                direct_done.write_text(json.dumps(stage_key))
        s = score(report, step)
        binder = None
        if s['failed']:
            if (d / 'pw-direct.json').exists():
                shutil.copy(d / 'pw-direct.json', odir / 'suite' / 'report.json')
            note = ''
            if drivers.exists():
                note = ('6. `suite/driver/` already holds the driver as it was bound to the PREVIOUS state of this product (one ticket ago): '
                        'extend and adapt it rather than starting over. Every NOT_PROVIDED it throws is a claim about that previous state: check each one again against the product as it is now before keeping it.\n')
            digest = lambda root: {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*')
                                   if p.is_file() and not p.is_symlink() and p.relative_to(root).parts[0] not in ('driver', 'node_modules', '.report.json', 'report.json', 'test-results')}
            bind_done, bind_kept = d / 'bind-done.json', d / 'driver-bound-kept'
            if bind_done.exists() and json.loads(bind_done.read_text()).get('stage') == stage_key and bind_kept.exists():
                binder = json.loads(bind_done.read_text())['binder']
                drv_tmp = odir / 'driver-bound'
                copy_driver(bind_kept, drv_tmp)
                prepare_suite(odir / 'suite', step, drv_tmp)
                fresh_instances()
                report, tail = run_suite(odir / 'suite', ports, d / 'pw-bound.json', app.config, tag={**stage_key, 'bound': tree_hash(bind_kept)})
                s2 = score(report, step)
                s2['direct'] = {k: s[k] for k in ('new_passed', 'regression_passed')}
                s = second_look(odir / 'suite', port, credit_direct(s2, s), app.config)
                (d / 'pw-tail.txt').write_text(tail)
                return s, binder, odir / 'suite' / 'driver'
            before = digest(odir / 'suite')
            o = launch(Spec(run_id=f'{key}-{step}-bind', workspace=odir, prompt=BINDER_PROMPT.format(url=f'http://localhost:{port}', dev_url=f'http://localhost:{port + 50}', dev_token=DEV_TOKENS.get(port + 50, ''), prev=note, own_port=port + 1000),
                            tools=('Read', 'Grep', 'Glob', 'Edit', 'Write', 'Bash'), model=model, effort=effort, out_dir=d / 'bind',
                            root=ROOT / 'binder' / key, extra_deny=(str(ROOT / 'chains'), str(ROOT / 'drivers'), str(ROOT / 'stage')), allowed_domains=('localhost',),
                            **BINDER_CAPS))
            sh(['fuser', '-k', f'{port + 1000}/tcp'], odir, check=False)  # the binder's own instance does not outlive it
            binder = cost(o)
            if o.error:
                raise SystemExit(f'{chain} {step}: binder {o.error} {o.reason}')
            after = digest(odir / 'suite')
            touched = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
            drv_tmp = odir / 'driver-bound'
            copy_driver(odir / 'suite' / 'driver', drv_tmp)  # the only part of the binder's work that is kept
            prepare_suite(odir / 'suite', step, drv_tmp)
            outside = [ln[3:] for ln in git(odir / 'app', 'status', '--porcelain').split('\n') if ln.strip() and not ln[3:].startswith(('judge.db', 'judge-', 'dist', 'node_modules'))]
            binder['touched_outside'] = touched + outside
            if outside:
                git(odir / 'app', 'checkout', '-q', '--', '.', check=False)
            copy_driver(drv_tmp, bind_kept)
            bind_done.write_text(json.dumps({'stage': stage_key, 'binder': binder}))
            fresh_instances()
            report, tail = run_suite(odir / 'suite', ports, d / 'pw-bound.json', app.config, tag={**stage_key, 'bound': tree_hash(bind_kept)})
            s2 = score(report, step)
            s2['direct'] = {k: s[k] for k in ('new_passed', 'regression_passed')}
            s = credit_direct(s2, s)
        s = second_look(odir / 'suite', port, s, app.config)
        (d / 'pw-tail.txt').write_text(tail)
        return s, binder, odir / 'suite' / 'driver'
    finally:
        for r in locals().get('replicas', []):
            r.stop()
        app.stop()


def credit_direct(bound, direct):
    """A scenario the product passed under the previous binding has the behaviour: a new binding that loses it (a
    slower verb timing out, a rewired screen) is a fault of the binding, never a defect of the product."""
    failed_direct = {x['title'] for x in direct['failed']}
    credited = [x for x in bound['failed'] if x['title'] not in failed_direct]
    for x in credited:
        bound[f"{x['kind']}_passed"] += 1
    bound['failed'] = [x for x in bound['failed'] if x['title'] in failed_direct]
    bound['credited_direct'] = sorted(x['title'] for x in credited)
    return bound


def judge_once_kept(chain, step, ws, rev, d, launch, Spec, model, effort, key):
    """judge_once, kept on disk once finished: a judgment of the same revision that a restart interrupted later (an
    appeal, the next step) is read back instead of being run again, so a long judgment is never lost to a restart."""
    kept = d / 'judgment.json'
    if kept.exists():
        k = json.loads(kept.read_text())
        if k.get('rev') == rev and k.get('key') == key:
            drv = d / 'driver-kept'
            s = k['s']
            if 'direct' in s and 'credited_direct' not in s and (d / 'pw-direct.json').exists():
                s = credit_direct(s, score(json.loads((d / 'pw-direct.json').read_text()), step))
            return s, k['b'], (drv if k['driver'] and drv.exists() else None)
    s, b, drv = judge_once(chain, step, ws, rev, d, launch, Spec, model, effort, key=key)
    if drv and drv.exists():
        copy_driver(drv, d / 'driver-kept')
    kept.write_text(json.dumps({'rev': rev, 'key': key, 's': s, 'b': b, 'driver': bool(drv and drv.exists())}))
    return s, b, (d / 'driver-kept' if drv and drv.exists() else None)


def judged(chain, step, ws, rev, d, confirmed, launch, Spec, model, effort, appeal=True):
    """A failure the first binding leaves is judged again by a fresh binder before it counts, unless an earlier
    judgment of this ticket already confirmed it. The better binding judges and serves the next ticket."""
    d.mkdir(parents=True, exist_ok=True)
    s, b, drv = judge_once_kept(chain, step, ws, rev, d, launch, Spec, model, effort, key=chain)
    binders = [b] if b else []
    names = {x['title'] for x in s['failed']}
    # beyond QA reports, a burst of regressions is the mark of a binding that did not follow a UI change: appeal it too
    burst = sum(x['kind'] == 'regression' for x in s['failed'] if x['title'] not in confirmed) >= 3
    if (appeal or burst) and s['build_ok'] and names - confirmed and b:
        (d / 'appeal').mkdir(exist_ok=True)
        s2, b2, drv2 = judge_once_kept(chain, step, ws, rev, d / 'appeal', launch, Spec, model, effort, key=chain + '-ap')
        if b2:
            binders.append(b2)
        if len(s2['failed']) < len(s['failed']):
            s2['first_binding_failed'] = sorted(names)
            s, drv = s2, drv2
    if drv and drv.exists():
        copy_driver(drv, ROOT / 'drivers' / chain)
    return s, binders


# ---------------------------------------------------------------- QA report and reviews

FIX_PROMPT = """The QA team tested the product at the end of the sprint and found the defects listed here. Each one is a behaviour asked by an earlier ticket (the ticket and its acceptance criterion are quoted) that the product does not have. Fix them in this repository, so that every listed behaviour works as described and nothing else breaks.

## Defects found by QA

{defects}"""


FIXED_TEXT = """

## Defects of the earlier rounds, fixed since

QA reported these in an earlier round of this sprint and they work now. Keep them working while you fix the defects above.

{fixed}"""


EARLIER_TEXT = """

## Earlier rounds on this report

This report has already been through fix rounds. Each round below lists the files it changed and the defects still reported after it. A defect that stays after several rounds is not where those rounds looked: find its cause before changing code again.

{rounds}"""


def earlier_rounds(ws, st):
    lines = []
    for i in range(len(st['fixes'])):
        files = git(ws, 'diff', '--name-only', st['commits'][i], st['commits'][i + 1]).split()
        after = [x['title'] for x in st['judgments'][i + 1]['failed']] if i + 1 < len(st['judgments']) else []
        lines.append(f"- Round {i + 1} changed {', '.join(files) or 'nothing'}; still reported after it: {'; '.join(after) or 'none'}")
    return '\n'.join(lines)


def fixed_text(fixed):
    return '\n'.join(f"- **{criterion_text(x['ticket'], x['title'])[0]}**: {x['title']}" for x in fixed)


def criterion_text(ticket_id, title):
    m = re.search(r'\bAC\s*(\d+)', title)
    text = (TICKETS / f'{ticket_id}.md').read_text()
    head = text.splitlines()[0][2:]
    if not m:
        return head, ''
    ac = re.search(rf'^{m.group(1)}\. .*?(?=^\d+\. |\n## |\Z)', text.split('## Acceptance criteria', 1)[-1], re.M | re.S)
    return head, (ac.group(0).strip() if ac else '')


def scenario_steps(ticket_id, title):
    """The steps of a scenario as a tester would write them in a bug report: its comments and the label of each check, in order, without its code."""
    f = SUITE / 'cases' / f'{ticket_id}.cases.ts'
    if not f.exists():
        return []
    src = f.read_text()
    start = src.find(f"test('{title}'")
    if start < 0:
        return []
    end = src.find('\ntest(', start + 1)
    body = src[start:end if end > 0 else len(src)]
    steps = []
    for m in re.finditer(r"^\s*//\s*(.+)$|expect(?:\.soft)?\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*?,\s*('(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`)\s*\)", body, re.M):
        text = m.group(1) or re.sub(r'\$\{[^}]*\}', '…', m.group(2)[1:-1])
        text = text.strip()
        if text and text not in steps and not text.lower().startswith(('not observable', 'eslint', 'ts-')):  # authoring notes are not steps
            steps.append(text)
    return steps


def defects_text(failed, build_log=None):
    if failed and not any(x['ran'] for x in failed) and build_log is not None:
        return ('- **The product does not build or start with the documented commands** '
                '(`pnpm build && pnpm db:migrate && pnpm db:seed && pnpm start`), so nothing could be tested. The end of the log:\n\n'
                '```\n' + build_log[-3000:] + '\n```')
    parts = []
    for x in failed:
        head, ac = criterion_text(x['ticket'], x['title'])
        steps = scenario_steps(x['ticket'], x['title'])
        lines = [f"- **{head}**", *[f'  {ln}' for ln in ac.split('\n') if ln.strip()],
                 *(['  Steps QA followed:', *[f'    - {st}' for st in steps]] if steps else []),
                 f"  Observed: {x.get('message') or 'the behaviour is not there'}"]
        parts.append('\n'.join(lines))
    return '\n'.join(parts)


CI_PROMPT = """The continuous integration could not build or start the product after your last delivery, with the commands the README documents (`pnpm build && pnpm db:migrate && pnpm db:seed && pnpm start` on a fresh database). Fix it in this repository, so that the product builds and starts from scratch, without changing what it does.

## Log

```
{log}
```"""


REVIEW_FIX_PROMPT = """Two reviewers read the code of the ticket you just delivered (quoted below) and reported findings. Address every finding listed under "Blocking" and "Should fix" in this repository; suggestions are optional. Keep the ticket's behaviour intact and the checks green.

{reports}

## The ticket that was delivered

{ticket}"""


def reviewer_prompt(name, base, head):
    body = (PKG / 'arms' / 'reviewers' / f'{name}.md').read_text().split('---', 2)[2].strip()
    return f'{body}\n\nBASE={base}\nHEAD={head}'


def has_findings(report):
    for section in ('Blocking', 'Should fix'):
        m = re.search(rf'###\s*{section}\s*\n(.*?)(?=\n###|\Z)', report or '', re.S)
        if m and m.group(1).strip() and not re.fullmatch(r'\s*(none\.?|-\s*none\.?)\s*', m.group(1).strip(), re.I):
            return True
    return False


# ---------------------------------------------------------------- one ticket

def run_step(chain, arm_name, a, step, ws, defs, last_id):
    from bench.config import DATA, EFFORT, MODEL
    from bench.session import Spec, launch
    out = DATA / 'tb' / chain / step
    if (out / 'result.json').exists():
        return json.loads((out / 'result.json').read_text())
    ticket = (TICKETS / f'{step}.md').read_text().strip()
    tools = ('Read', 'Grep', 'Glob', 'Edit', 'Write', 'Bash', 'Task') + (('Skill',) if a['skills_dir'] else ())
    sp = out / 'state.json'
    st = json.loads(sp.read_text()) if sp.exists() else None

    def save():
        sp.write_text(json.dumps(st, indent=1))

    def session(prompt_parts, run_id, d, subject, method=True, qa=False):
        git(ws, 'reset', '-q', '--hard')
        git(ws, 'clean', '-fdq')
        install_arm(ws, a)
        parts = list(prompt_parts)
        if method and a['instruction']:
            parts.append(a['instruction'])
        parts.append(defs['closing'])
        # the fix rounds of one QA report are one conversation: each round resumes the previous one, with all it read and tried
        keep = out / 'qa-session' if qa else None
        resume = st.get('qa_session') if qa and keep is not None and any(keep.glob(f"cfg/projects/*/{st.get('qa_session')}.jsonl")) else None
        o = launch(Spec(run_id=run_id, workspace=ws, prompt='\n\n'.join(parts), tools=tools, model=MODEL, effort=EFFORT,
                        out_dir=d, extra_deny=HIDDEN, allowed_domains=('localhost',), keep=keep, resume=resume, **CAPS))  # its own server on localhost, nothing else
        c = cost(o)
        if qa and not o.error and o.init.get('session_id'):
            st['qa_session'] = o.init['session_id']
        if o.error:
            git(ws, 'reset', '-q', '--hard')
            git(ws, 'clean', '-fdq')
            raise SystemExit(f'{chain} {run_id}: {o.error} {o.reason}')
        git(ws, 'add', '-A')
        git(ws, 'commit', '-q', '--no-verify', '--allow-empty', '-m', subject)
        return c, git(ws, 'rev-parse', 'HEAD').strip()

    def review(name, base, head, d):
        git(ws, 'reset', '-q', '--hard', head)
        o = launch(Spec(run_id=f'{chain}-{step}-{name}', workspace=ws, prompt=reviewer_prompt(name, base, head), tools=('Read', 'Grep', 'Glob', 'Bash'),
                        model=MODEL, effort=EFFORT, out_dir=d, extra_deny=HIDDEN, **REVIEW_CAPS))
        git(ws, 'reset', '-q', '--hard', head)
        git(ws, 'clean', '-fdq')
        if o.error:
            raise SystemExit(f'{chain} {step} {name}: {o.error} {o.reason}')
        return cost(o), (o.result or {}).get('result') or ''

    if st is None:
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        before = git(ws, 'rev-parse', 'HEAD').strip()
        impl, after = session(['Deliver the following ticket in this repository.', ticket], f'{chain}-{step}', out / 'impl',
                              f"{step}: {ticket.splitlines()[0].split(': ', 1)[-1]}")
        st = {'before': before, 'delivered': after, 'impl': impl, 'reviews': {}, 'review_fix': None, 'commits': [], 'fixes': [],
              'judgments': [], 'binders': []}
        save()
    if a['reviewers'] and not st['commits']:
        for name in ('code-reviewer', 'consistency-reviewer'):
            if name not in st['reviews']:
                c, report = review(name, st['before'], st['delivered'], out / name)
                (out / f'{name}.md').write_text(report)
                st['reviews'][name] = {**c, 'findings': has_findings(report)}
                save()
        if any(r['findings'] for r in st['reviews'].values()) and not st['review_fix']:
            git(ws, 'reset', '-q', '--hard', st['delivered'])
            reports = '\n\n'.join((out / f'{n}.md').read_text() for n in ('code-reviewer', 'consistency-reviewer'))
            c, sha = session([REVIEW_FIX_PROMPT.format(reports=reports, ticket=ticket)], f'{chain}-{step}-revfix', out / 'review-fix',
                             f'{step}: review fixes')
            st['review_fix'] = {**c, 'commit': sha}
            save()
    if not st['commits']:
        st['commits'] = [st['review_fix']['commit'] if st.get('review_fix') else st['delivered']]
        save()
    qa = step == last_id or int(step[1:]) % SPRINT == 0
    while True:
        k = len(st['judgments'])
        if k < len(st['commits']):
            confirmed = {x['title'] for j in st['judgments'] for x in j['failed']}
            prev = out.parent / f'T{int(step[1:]) - 1:03d}' / 'result.json'
            if prev.exists():  # failures the previous ticket's judgment already confirmed are not a new burst
                confirmed |= {x['title'] for x in json.loads(prev.read_text())['oracle']['failed']}
            s, binders = judged(chain, step, ws, st['commits'][k], out / 'judge' if k == 0 else out / f'fix-{k}' / 'judge', confirmed, launch, Spec, MODEL, EFFORT,
                               appeal=qa)  # an appeal only where the judgment reaches the agent: a QA report
            st['judgments'].append(s)
            st['binders'] += binders
            save()
            continue
        s = st['judgments'][-1]
        broken = not s['build_ok']  # like a CI: a product that does not start is reported at once, whatever the sprint
        if not s['failed'] or (not qa and not broken):
            break
        limit = st.get('max_fix_rounds', MAX_FIX_ROUNDS)
        if len(st['fixes']) >= limit:
            raise SystemExit(f"ALERT {chain} {step}: still {len(s['failed'])} failing scenarios (build ok: {s['build_ok']}) after {limit} rounds; the chain stops here")
        n = len(st['fixes']) + 1
        git(ws, 'reset', '-q', '--hard', st['commits'][-1])
        jd = out / 'judge' if len(st['judgments']) == 1 else out / f"fix-{len(st['judgments']) - 1}" / 'judge'
        log = (jd / 'app-build.log').read_text() if not s['build_ok'] and (jd / 'app-build.log').exists() else None
        now = {x['title'] for x in s['failed']}
        fixed = list({x['title']: x for j in st['judgments'][:-1] for x in j['failed'] if x['title'] not in now}.values())
        prompt = (FIX_PROMPT.format(defects=defects_text(s['failed'], log)) + (FIXED_TEXT.format(fixed=fixed_text(fixed)) if fixed else '')
                  if qa else CI_PROMPT.format(log=(log or '')[-3000:]))
        if qa and st['fixes'] and not st.get('qa_session'):  # earlier rounds ran without a kept conversation: they are recounted instead
            prompt += EARLIER_TEXT.format(rounds=earlier_rounds(ws, st))
        c, sha = session([prompt], f'{chain}-{step}-qa{n}', out / f'fix-{n}' / 'impl',
                         f'{step}: {"QA" if qa else "CI"} fixes, round {n}', qa=qa)
        st['fixes'].append(c)
        st['commits'].append(sha)
        save()
    after = st['commits'][-1]
    git(ws, 'reset', '-q', '--hard', after)
    tc = jailed('pnpm typecheck', [ws], ws)
    reviews_usd = sum(r['usd'] for r in st['reviews'].values()) + (st['review_fix']['usd'] if st.get('review_fix') else 0)
    first, last = st['judgments'][0], st['judgments'][-1]
    row = {'chain': chain, 'arm': arm_name, 'step': step, 'rank': int(step[1:]), 'qa_step': qa, 'commit_before': st['before'], 'commit_after': after,
           'impl': st['impl'], 'reviews': st['reviews'], 'review_fix': st.get('review_fix'), 'fixes': st['fixes'],
           'usd_total': round(st['impl']['usd'] + reviews_usd + sum(f['usd'] for f in st['fixes']), 4),
           'binder': {'usd': round(sum(b['usd'] for b in st['binders']), 4), 'sessions': len(st['binders']),
                      'touched_outside': sorted({p for b in st['binders'] for p in b.get('touched_outside', [])})},
           'typecheck_ok': tc.returncode == 0, **diff_stats(ws, st['before'], after), 'cumulative': diff_stats(ws, START, after),
           'oracle_delivery': first, 'oracle': last, 'open_defects': len(last['failed']),
           'finished': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    (out / 'result.json').write_text(json.dumps(row, indent=1))
    return row


def main(arm_name, rep, last=None):
    chain = chain_name(arm_name, rep)
    setup_env(chain)
    defs = json.loads((PKG / 'arms' / 'arms.json').read_text())
    a = defs['arms'][arm_name]
    ids = tickets()
    if last:
        ids = ids[:ids.index(last) + 1]
    ws = init_chain(chain)
    for step in ids:
        row = run_step(chain, arm_name, a, step, ws, defs, ids[-1])
        o = row['oracle']
        print(time.strftime('%H:%M:%S'), chain, step, f"${row['usd_total']} (impl {row['impl']['usd']}, {row['impl']['minutes']}min)",
              f"open defects {row['open_defects']}{' QA' if row['qa_step'] else ''},",
              f"new {o['new_passed']}/{o['new_total']} regr {o['regression_passed']}/{o['regression_total']}",
              f"binder ${row['binder']['usd']}", flush=True)


if __name__ == '__main__':
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else None)
