"""Trusted read-only steps. No generated source, plugins, shell strings or model calls."""
import concurrent.futures as futures
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parent))
from isolation import GIT, confine_linux

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / 'bin/agent-evidence'
LIMIT = 1024 * 1024
DENY = ('credentials', 'secrets', 'secret.', 'id_rsa', 'auth.', 'token.')
STATUS = ('complete', 'no_matches', 'partial', 'blocked', 'invalid')


def fail(reason, **extra):
    return dict(status='blocked', reason=reason, **extra)


def unique_keys(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError('duplicate')
    return obj


def reject_constant(_):
    raise ValueError('not JSON')


def allowed(path):
    parts = path.split('/')
    return (len(path.encode()) <= 384 and len(parts) <= 32 and
            not any(not part or part.startswith('.') or part.lower().startswith(DENY) for part in parts)
            and not any(ord(c) < 32 for c in path) and path.endswith(('.json', '.toml')))


def open_relative(path):
    # Resolve every component against the already opened directory, never a symlink.
    fd = os.open('.', os.O_RDONLY | os.O_DIRECTORY)
    try:
        *dirs, leaf = path.split('/')
        for part in dirs:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)


def inspect_file(path, cache):
    try:
        fd = open_relative(path)
        with os.fdopen(fd, 'rb', buffering=0) as stream:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > LIMIT:
                return fail('unsafe_or_oversize'), False
            raw = stream.read(LIMIT + 1)
            after = os.fstat(fd)
        if len(raw) != before.st_size or before.st_ctime_ns != after.st_ctime_ns:
            return fail('input_changed'), False
    except OSError:
        return fail('unavailable_or_link'), False
    digest = hashlib.sha256(raw).hexdigest()
    if cache and cache['digest'] == digest:
        return cache, True
    try:
        text = raw.decode('utf-8')
        if path.endswith('.toml'):
            tomllib.loads(text)
        else:
            json.loads(text, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    except (ValueError, RecursionError, OverflowError) as exc:
        return dict(status='invalid', line=getattr(exc, 'lineno', None), digest=digest), False
    return dict(status='complete', digest=digest), False


class Execution:
    def __init__(self, cache):
        self.deadline = time.monotonic() + 12
        self.cache = cache
        self.hits = self.ops = self.reused = 0
        self.searches = {}
        self.checked = {}

    def invoke(self, argv, data=None):
        left = self.deadline - time.monotonic()
        if left <= 0 or self.ops >= 48:
            raise TimeoutError
        self.ops += 1
        return subprocess.run(argv, input=data or b'', stderr=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, timeout=min(10, left), check=False)

    def search(self, terms):
        key = tuple(dict.fromkeys(terms))
        self.reused += len(terms) - len(key)
        if key in self.searches:
            self.reused += 1
            return self.searches[key]
        proc = self.invoke([str(EVIDENCE), *key])
        data = json.loads(proc.stdout)
        status = data.get('status')
        if status == 'blocked':
            return fail('discovery_blocked')
        rows = data.get('rows')
        counts = data.get('hits_by_term')
        if (status not in STATUS[:3] or proc.returncode != STATUS.index(status)
                or not isinstance(rows, list) or len(rows) > 80 or len(counts) != len(key)
                or data['matched_lines'] != len(rows) + data['omitted_lines']
                or any(not isinstance(p, str) or not 0 < n or not ix
                       or any(not 0 <= i < len(key) for i in ix) for p, n, ix in rows)):
            return fail('invalid_evidence')
        if status != 'partial' and (data['omitted_lines'] or data['skipped'] or
                [sum(i in ix for _, _, ix in rows) for i in range(len(key))] != counts):
            return fail('inconsistent_counts')
        data.pop('elapsed_ms', None)
        self.searches[key] = data
        return data

    def audit(self, paths, workers):
        todo = list(dict.fromkeys(paths))
        if not all(allowed(p) for p in todo):
            return fail('expected_visible_nonsecret_json_or_toml')
        if self.ops + len(todo) + 1 > 48:
            return fail('operation_budget')
        ignored = self.invoke([GIT, '--no-optional-locks', 'check-ignore', '--stdin', '-z'],
                              b''.join(os.fsencode(p) + b'\0' for p in todo))
        if ignored.returncode != 1:
            return fail('ignored_or_unverifiable_path')
        unchecked = [p for p in todo if p not in self.checked]
        self.reused += len(paths) - len(unchecked)
        self.ops += len(unchecked)
        with futures.ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = {p: pool.submit(inspect_file, p, self.cache.get(p)) for p in unchecked}
            for path, job in jobs.items():
                result, hit = job.result(timeout=max(0, self.deadline - time.monotonic()))
                self.hits += int(hit)
                self.checked[path] = result
        checks = {p: {k: v for k, v in self.checked[p].items() if k != 'digest'} for p in todo}
        pending = [p for p in checks if checks[p]['status'] == 'blocked']
        invalid = [p for p in checks if checks[p]['status'] == 'invalid']
        return dict(status='partial' if pending else ('invalid' if invalid else 'complete'),
                    checks=checks, pending=pending, invalid=invalid)

    def run(self, request):
        name, args = request['skill'], request['args']
        if name == 'audit':
            return self.audit(args, request['workers'])
        discovery = self.search(args)
        if name == 'evidence' or discovery['status'] != 'complete':
            return discovery
        paths = list(dict.fromkeys(p for p, _, _ in discovery['rows'] if p.endswith(('.json', '.toml'))))
        if not paths:
            return dict(status='no_matches', reason='no_matching_configs', evidence=discovery)
        if len(paths) > 16:
            return dict(status='partial', reason='narrow_config_scope', evidence=discovery,
                        pending_count=len(paths))
        result = self.audit(paths, request['workers'])
        result['evidence'] = discovery
        return result


def main():
    payload = json.load(sys.stdin)
    engine = Execution(payload['cache'])
    probe = engine.invoke([GIT, '--no-optional-locks', 'rev-parse', '--is-inside-work-tree', '--show-prefix'])
    if probe.returncode or probe.stdout != b'true\n\n':
        print(json.dumps(dict(results=[fail('not_git_root')], steps=1, reused=0, hits=0, checked={})))
        return
    results = []
    for request in payload['jobs']:
        try:
            result = engine.run(request)
        except (OSError, ValueError, KeyError, TypeError, TimeoutError, subprocess.TimeoutExpired):
            result = fail('step_error_or_limit')
        results.append(result)
        if result['status'] == 'blocked':
            break
    print(json.dumps(dict(results=results, steps=engine.ops, reused=engine.reused,
                          hits=engine.hits, checked=engine.checked), separators=(',', ':')))


if __name__ == '__main__':
    if sys.platform == 'linux':
        confine_linux()
    main()
