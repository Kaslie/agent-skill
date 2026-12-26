"""Shared local skill runtime; no network provider, dynamic imports or generated code."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import time
from isolation import ENV, RG, worker_command

LIB = Path(__file__).resolve().parent
BIN = LIB.parents[1] / 'bin'
STATE = Path.home() / '.local/state/agent-skills'
CLIENTS = ('omp', 'vibe', 'opencode', 'manual')
NAMES = ('evidence', 'audit', 'impact')
STATUSES = ('complete', 'no_matches', 'partial', 'blocked', 'invalid')


def packed(obj):
    return json.dumps(obj, separators=(',', ':'), sort_keys=True)


def fingerprint(value):
    return hashlib.sha256(packed(value).encode()).hexdigest()


def database(directory=STATE):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise ValueError('private state directory required')
    db = sqlite3.connect(directory / 'local.sqlite', timeout=3)
    db.row_factory = sqlite3.Row
    db.executescript('''
        CREATE TABLE IF NOT EXISTS releases(
          name TEXT, version INTEGER, workers INTEGER, abi TEXT, receipt TEXT,
          PRIMARY KEY(name,version));
        CREATE TABLE IF NOT EXISTS active(name TEXT PRIMARY KEY, version INTEGER);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        INSERT OR IGNORE INTO settings VALUES('salt',hex(randomblob(32)));
        CREATE TRIGGER IF NOT EXISTS immutable_update BEFORE UPDATE ON releases
          BEGIN SELECT RAISE(ABORT, 'immutable release'); END;
        CREATE TRIGGER IF NOT EXISTS immutable_delete BEFORE DELETE ON releases
          BEGIN SELECT RAISE(ABORT, 'immutable release'); END;
        CREATE TABLE IF NOT EXISTS history(at INTEGER, action TEXT, name TEXT, version INTEGER);
        CREATE TABLE IF NOT EXISTS candidates(name TEXT PRIMARY KEY, parent INTEGER, workers INTEGER,
          reason TEXT, abi TEXT, digest TEXT);
        CREATE TABLE IF NOT EXISTS runs(at INTEGER, client TEXT, name TEXT, version INTEGER,
          outcome TEXT, elapsed_ms REAL, steps INTEGER, reused INTEGER, hits INTEGER,
          output_bytes INTEGER, workload TEXT, width INTEGER);
        CREATE INDEX IF NOT EXISTS by_release ON runs(name,version,at);
        CREATE TABLE IF NOT EXISTS cache(scope TEXT, path_key TEXT, record TEXT, expires INTEGER,
          PRIMARY KEY(scope,path_key));
        CREATE TABLE IF NOT EXISTS trials(at INTEGER, client TEXT, model TEXT, scenario TEXT,
          method TEXT, ok INTEGER, elapsed_ms REAL, calls INTEGER, tools INTEGER,
          input_tokens INTEGER, output_tokens INTEGER, output_bytes INTEGER, environment TEXT);
    ''')
    return db


def abi():
    if not RG:
        raise ValueError('ripgrep missing from trusted binary directories')
    files = [LIB/'engine.py', LIB/'runtime.py', LIB/'releases.py', LIB/'isolation.py', BIN/'agent-evidence', BIN/'agent-skill']
    tools = [Path('/usr/bin/git'), Path(RG), Path(sys.executable)]
    if sys.platform == 'darwin':
        tools.append(Path('/usr/bin/sandbox-exec'))
    return fingerprint([sys.version, [hashlib.sha256(p.read_bytes()).hexdigest() for p in files],
                        [(str(p.resolve()), p.stat().st_mtime_ns) for p in tools]])


def contract(name, workers):
    if name not in NAMES or type(workers) is not int or workers not in (1, 2, 4):
        raise ValueError('unsupported workflow')
    audit = name == 'audit'
    return dict(id=name, purpose={'audit':'Validate visible JSON/TOML syntax without disclosing values',
        'evidence':'Find deduplicated literal locations','impact':'Find matching JSON/TOML files and verify their syntax'}[name],
        input={'type':'array','minItems':1,'maxItems':16 if audit else 32,
               'items':{'type':'string','minLength':1,'maxLength':384 if audit else 256}},
        output={'type':'object','required':['status'],'properties':{'status':{'enum':STATUSES}}},
        steps={'evidence':['search'],'audit':['audit'],'impact':['search','audit-matched-configs']}[name],
        dependencies=['git','rg','sandbox-exec' if sys.platform=='darwin' else 'Landlock ABI 3+ and libseccomp','Python >=3.11'], permissions=['workspace.read'],
        preconditions=['authorized Git worktree root','visible nonignored inputs','approved runtime digest'],
        postconditions=['verified line counts or explicit partial status','never return source values'],
        validation='regression suite and release digest', fallback='native permission-checked tools',
        workers=workers, timeout_seconds=15, max_steps=48)


def validate(job):
    if not isinstance(job, dict) or set(job) != {'skill','args'}:
        raise ValueError('expected skill and args only')
    schema = contract(job['skill'], 2)['input']
    args = job['args']
    if not isinstance(args, list) or not 1 <= len(args) <= schema['maxItems']:
        raise ValueError('argument count out of bounds')
    if any(not isinstance(a,str) or not 1 <= len(a) <= schema['items']['maxLength']
           or any(ord(c)<32 for c in a) for a in args):
        raise ValueError('invalid argument')


def active(db, name):
    return db.execute('SELECT * FROM releases JOIN active USING(name,version) WHERE name=?',(name,)).fetchone()


def release_digest(name, version, workers, identity):
    return fingerprint([contract(name,workers),version,identity])


def install(db, name, workers, identity, version, action):
    receipt = release_digest(name,version,workers,identity)
    db.execute('INSERT INTO releases VALUES(?,?,?,?,?)',(name,version,workers,identity,receipt))
    activate(db,name,version,action)


def activate(db, name, version, action):
    db.execute('INSERT OR REPLACE INTO active VALUES(?,?)',(name,version))
    db.execute('INSERT INTO history VALUES(unixepoch(),?,?,?)',(action,name,version))
    db.execute('DELETE FROM candidates WHERE name=?',(name,))


def worker(root, jobs, cache):
    cmd = worker_command()
    proc = subprocess.Popen(cmd, cwd=root, env=ENV, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        out,_ = proc.communicate(packed(dict(jobs=jobs,cache=cache)).encode(),timeout=15)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid,signal.SIGKILL)
        proc.communicate()
        raise ValueError('execution deadline; no automatic replay') from None
    if proc.returncode or len(out)>256*1024:
        raise ValueError('sandbox or execution failure; use native tools')
    result = json.loads(out)
    if not 1 <= len(result['results']) <= len(jobs) or not 0 <= result['steps'] <= 48:
        raise ValueError('invalid execution receipt')
    for r in result['results']:
        if r.get('status') not in STATUSES:
            raise ValueError('invalid workflow status')
    return result


def observe(db, row):
    if row['name']=='evidence':
        return
    # Only verified independent, unbatched workloads qualify. No generated executable text.
    data = db.execute('''SELECT count(DISTINCT workload), avg(width) FROM runs
            WHERE name=? AND version=? AND outcome='complete' AND width>=2 AND hits=0''',
            (row['name'],row['version'])).fetchone()
    if data[0]<3:
        return
    target = 4 if data[1]>=4 else 1 if data[1]<=2 else 2
    if target == row['workers']:
        return
    digest = fingerprint([row['receipt'],target])
    db.execute('INSERT OR IGNORE INTO candidates VALUES(?,?,?,?,?,?)',
               (row['name'],row['version'],target,'recurring_verified_batch_width',row['abi'],digest))


def execute(db, root, jobs, client='manual', session=None):
    start = time.monotonic()
    if client not in CLIENTS or not isinstance(jobs,list) or not 1 <= len(jobs) <= 4:
        raise ValueError('invalid client or batch size')
    if session and not re.fullmatch('[a-zA-Z0-9_-]{1,64}',session):
        raise ValueError('expected nonsecret session tag')
    identity = abi()
    versions = []
    requests = []
    for job in jobs:
        validate(job)
        row = active(db,job['skill'])
        if not row or row['abi']!=identity or row['receipt']!=release_digest(row['name'],row['version'],row['workers'],identity):
            raise ValueError('inactive or changed dependency; revalidate before reuse')
        versions.append(row)
        requests.append(dict(job,workers=row['workers']))
    salt = db.execute("SELECT value FROM settings WHERE key='salt'").fetchone()[0]
    scope = fingerprint([salt,client,session,str(root.resolve()),identity,[r['receipt'] for r in versions]])
    cached = {}
    if session:
        for job in jobs:
            if job['skill']!='audit':
                continue
            for path in set(job['args']):
                hit = db.execute('SELECT record FROM cache WHERE scope=? AND path_key=? AND expires>unixepoch()',
                                 (scope,fingerprint([salt,path]))).fetchone()
                if hit:
                    record = json.loads(hit[0])
                    if isinstance(record,dict) and record.get('status')=='complete' and set(record)=={'status','digest'}:
                        cached[path] = record
    result = worker(root,requests,cached)
    checked = result.pop('checked')
    result['pending_jobs'] = list(range(len(result['results']),len(jobs)))
    result['versions'] = [r['version'] for r in versions]
    elapsed = round((time.monotonic()-start)*1000,2)
    result['elapsed_ms'] = elapsed
    outcomes = [r['status'] for r in result['results']]
    status = next((s for s in ['blocked','partial','invalid','no_matches'] if s in outcomes),'complete')
    result['status'] = status
    single = len(jobs)==1
    row = versions[0]
    with db:
        db.execute('DELETE FROM cache WHERE expires<=unixepoch()')
        if session:
            for path,record in checked.items():
                if record['status']=='complete':
                    db.execute('INSERT OR REPLACE INTO cache VALUES(?,?,?,unixepoch()+1800)',
                               (scope,fingerprint([salt,path]),packed(record)))
        db.execute('INSERT INTO runs VALUES(unixepoch(),?,?,?,?,?,?,?,?,?,?,?)',
                   (client,row['name'] if single else 'batch',row['version'] if single else 0,
                    status,elapsed,result['steps'],result['reused'],result['hits'],len(packed(result)),
                    fingerprint([salt,str(root.resolve()),[(j['skill'],sorted(set(j['args']))) for j in jobs],
                                 sorted((p,r.get('digest')) for p,r in checked.items())]),len(checked)))
        db.execute('DELETE FROM runs WHERE rowid <= (SELECT max(rowid)-10000 FROM runs)')
        db.execute('DELETE FROM cache WHERE rowid <= (SELECT max(rowid)-2048 FROM cache)')
        if single and status=='complete':
            observe(db,row)
    return result
