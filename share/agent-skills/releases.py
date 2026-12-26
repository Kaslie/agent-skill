"""Operator-only release operations. Nothing in a workspace supplies executable code."""
import json
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

from isolation import worker_command
from runtime import (NAMES, ENV, abi, activate, active, contract, fingerprint, install,
                     release_digest, worker)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def regression(workers):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        subprocess.run(['/usr/bin/git','init','-q'],cwd=root,env=ENV,check=True,timeout=4)
        # Verify actual restrictions, not just successful sandbox startup.
        probe = worker_command()[:-1] + ['-c', '''
import os, socket, sys
sys.path.insert(0, sys.argv[1])
if sys.platform == 'linux':
    from isolation import confine_linux
    confine_linux()
def bind_socket():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
for operation in (lambda: open('write-probe','wb'), bind_socket):
    try:
        obj=operation()
    except OSError as error:
        if error.errno not in (1,13,30):
            raise
    else:
        sys.exit(1)
''', str(Path(__file__).resolve().parent)]
        subprocess.run(probe,cwd=root,env=ENV,check=True,timeout=5)
        (root/'good.json').write_text('{"mode":"delta", "count":3}\n')
        (root/'other.toml').write_text('mode="delta"\n')
        (root/'bad.json').write_text('{"mode":1,"mode":2}')
        (root/'.gitignore').write_text('ignored.json\n')
        (root/'ignored.json').write_text('{}')
        (root/'link.json').symlink_to(root/'good.json')
        def job(name,*args):
            return dict(skill=name,args=list(args),workers=workers)
        audit = job('audit','good.json','other.toml','good.json')
        test = worker(root,[job('evidence','delta','elt','delta'),job('impact','delta'),audit,
                            job('audit','bad.json','link.json')],{})
        search,impact,checks,problem = test['results']
        require(search['hits_by_term']==[2,2] and search['matched_lines']==2,'overlap or duplicate regression')
        require(impact['status']=='complete' and set(impact['checks'])=={'good.json','other.toml'},'composition regression')
        require(checks['status']=='complete' and test['reused']>=3,'reuse regression')
        require(problem['pending']==['link.json'] and problem['invalid']==['bad.json'],'unsafe input or invalid config accepted')
        saved = test['checked']
        (root/'good.json').write_text('{"mode":}')
        test = worker(root,[audit,job('evidence','unseen'),job('audit','ignored.json'),audit],saved)
        require(test['hits']==1 and test['results'][0]['invalid']==['good.json'],'cache invalidation regression')
        require([r['status'] for r in test['results']]==['invalid','no_matches','blocked'],'incomplete stop behavior')
        require(worker(root,[job('audit','../unsafe.json')],{})['results'][0]['status']=='blocked','traversal accepted')
    return 'passed'


def bootstrap(db):
    require(not db.execute('SELECT 1 FROM releases LIMIT 1').fetchone(),'already initialized')
    identity = abi()
    regression(2)
    require(identity==abi(),'dependencies changed while validating')
    with db:
        for name in NAMES:
            install(db,name,2,identity,1,'initial-validation')
    return dict(initialized=NAMES,regression='passed')


def describe(db):
    result = []
    identity = abi()
    for name in NAMES:
        r = active(db,name)
        if r:
            result.append(dict(contract(name,r['workers']), version=r['version'],
                          compatible=r['receipt']==release_digest(name,r['version'],r['workers'],identity)))
    return dict(releases=result,candidates=[dict(r) for r in db.execute('SELECT * FROM candidates')],
                history=[dict(r) for r in db.execute('SELECT * FROM history ORDER BY rowid DESC LIMIT 12')])


def compare(name,old,new):
    # Compare identical fresh sandbox runs, alternating order. Never benchmark private data.
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()
        subprocess.run(['/usr/bin/git','init','-q'],cwd=root,env=ENV,check=True,timeout=4)
        paths = [f'{i}.json' for i in range(8 if new>old else 2)]
        for p in paths:
            (root/p).write_text(json.dumps({'mode':'delta','count':list(range(256))}))
        timings={old:[],new:[]}
        for n in range(3):
            for count in ((old,new) if n%2==0 else (new,old)):
                start=time.monotonic()
                job=dict(skill=name,args=paths if name=='audit' else ['delta'],workers=count)
                result=worker(root,[job],{})['results'][0]
                require(result['status']=='complete' and set(result['checks'])==set(paths),'incomplete trial')
                timings[count].append((time.monotonic()-start)*1000)
        return {k:round(statistics.median(t),2) for k,t in timings.items()}


def approve(message):
    # No noninteractive --yes, and the confirmation nonce cannot come from the model prompt.
    import secrets
    nonce=secrets.token_hex(4)
    with open('/dev/tty','w') as out, open('/dev/tty','r') as inp:
        print(f'{message}\nType {nonce} to approve this exact operation: ',end='',file=out,flush=True)
        require(inp.readline().strip()==nonce,'not approved')


def release(db,action,name,version=None):
    current=active(db,name)
    require(current is not None,'inactive workflow')
    identity=abi()
    workers=current['workers']
    number=db.execute('SELECT max(version)+1 FROM releases WHERE name=?',(name,)).fetchone()[0]
    timings=None
    if action=='rollback':
        row=db.execute('SELECT * FROM releases WHERE name=? AND version=?',(name,version)).fetchone()
        require(row and row['version']!=current['version'] and row['receipt']==release_digest(name,version,row['workers'],identity),
                'unknown, active or incompatible version')
        workers=row['workers']
        number=version
    elif action=='promote':
        item=db.execute('SELECT * FROM candidates WHERE name=?',(name,)).fetchone()
        require(item and item['abi']==identity and item['parent']==current['version'] and
                item['digest']==fingerprint([current['receipt'],item['workers']]),'no compatible candidate')
        workers=item['workers']
        timings=compare(name,current['workers'],workers)
        require(timings[workers]<timings[current['workers']]*0.95,f'no measured benefit: {timings}')
    elif action=='revalidate':
        require(current['abi']!=identity,'already compatible; use selftest')
    else:
        raise ValueError('unsupported action')
    regression(workers)
    approve(f'{action}: {name} v{current["version"]} -> v{number}, read-only, workers={workers}, runtime={identity}, median ms={timings}')
    with db:
        db.execute('BEGIN IMMEDIATE')
        require(abi()==identity and active(db,name)['receipt']==current['receipt'],'state changed during approval')
        if action=='rollback':
            activate(db,name,number,action)
        else:
            install(db,name,workers,identity,number,action)
    return dict(action=action,name=name,version=number)
