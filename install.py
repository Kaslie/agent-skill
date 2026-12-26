#!/usr/bin/env python3
"""Install the reviewed local runtime and three native SKILL.md entries, never provider settings."""
import argparse
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
HOME = Path.home()
LIB = Path('.local/share/agent-skills')
BIN = Path('.local/bin')
STATE = HOME/'.local/state/agent-skills'
PYTHON = Path(sys.executable).absolute()


def stage_files(root):
    files = {}
    for src in (SOURCE/'share/agent-skills').glob('*.py'):
        files[LIB/src.name] = src.read_bytes()
    for name in ('agent-skill', 'agent-evidence'):
        # Pin the chosen interpreter, including on systems with an older /usr/bin/python3.
        body = (SOURCE/'bin'/name).read_bytes().split(b'\n',1)[1]
        files[BIN/name] = f'#!{PYTHON} -IB\n'.encode()+body
    for name in ('local-audit','local-impact','local-evidence'):
        path = Path('skills')/name/'SKILL.md'
        files[Path('.agents')/path] = (SOURCE/path).read_bytes()
    for path, data in files.items():
        dest = root/path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o755 if path.parent==BIN else 0o644)
    return files


def validate(root):
    subprocess.run([str(root/BIN/'agent-skill'), 'selftest'],check=True,
                   env={'HOME':str(root),'PATH':'/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin'},timeout=70)


def update_registry(upgrade):
    sys.path.insert(0,str(HOME/LIB))
    from runtime import NAMES, abi, active, database, install, release_digest
    from contextlib import closing
    with closing(database()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        identity=abi()
        for name in NAMES:
            old=active(db,name)
            if old and old['receipt']==release_digest(name,old['version'],old['workers'],identity):
                continue
            if old and not upgrade:
                raise SystemExit('Runtime changed; review the update and run install.py --upgrade.')
            version=db.execute('SELECT coalesce(max(version),0)+1 FROM releases WHERE name=?',(name,)).fetchone()[0]
            install(db,name,old['workers'] if old else 2,identity,version,'operator-upgrade' if old else 'initial-validation')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upgrade',action='store_true',help='approve replacing an existing installation after tests and backup')
    args=parser.parse_args()
    if sys.version_info<(3,11) or sys.platform not in ('darwin','linux'):
        raise SystemExit('Requires Python 3.11+ on macOS or Linux.')
    if any(c.isspace() for c in str(PYTHON)) or len(os.fsencode(PYTHON))>110:
        raise SystemExit('Choose a shorter absolute interpreter path without whitespace.')
    os.umask(0o077)
    (HOME/'.local').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=HOME/'.local',prefix='agent-skill-stage-') as temp:
        stage=Path(temp)
        files=stage_files(stage)
        changes=[]
        for rel,data in files.items():
            target=HOME/rel
            if target.is_symlink() or not target.resolve().is_relative_to(HOME.resolve()):
                raise SystemExit(f'Refusing linked destination: {target}')
            if target.exists():
                if target.read_bytes()==data and (rel.parent!=BIN or os.access(target,os.X_OK)):
                    continue
                if not args.upgrade:
                    raise SystemExit(f'Existing file: {target}. Review before using --upgrade.')
            changes.append(rel)
        validate(stage)
        backup=None
        if any((HOME/p).exists() for p in changes):
            backup=Path(tempfile.mkdtemp(dir=HOME/'.local',prefix='agent-skill-backup-'))
            for rel in changes:
                if (HOME/rel).exists():
                    (backup/rel).parent.mkdir(parents=True,exist_ok=True)
                    shutil.copy2(HOME/rel,backup/rel)
            if (STATE/'local.sqlite').is_file():
                from contextlib import closing
                with closing(sqlite3.connect(STATE/'local.sqlite')) as src, closing(sqlite3.connect(backup/'local.sqlite')) as dst:
                    src.backup(dst)
            print('Backup:',backup)
        applied=[]
        try:
            for rel in changes:
                target=HOME/rel
                target.parent.mkdir(parents=True,exist_ok=True)
                os.replace(stage/rel,target)
                applied.append(rel)
            update_registry(args.upgrade)
        except BaseException:
            for rel in reversed(applied):
                if backup and (backup/rel).exists():
                    shutil.copy2(backup/rel,HOME/rel)
                else:
                    (HOME/rel).unlink()
            raise
        print(f'{len(changes)} files installed. Command: {HOME/BIN/"agent-skill"}; discovery: {HOME/".agents/skills"}')


if __name__=='__main__':
    main()
