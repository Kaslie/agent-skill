"""Synthetic local benchmarks; store measurements, never prompts, tool output or repository content."""
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request

from contextlib import closing
from isolation import RG
from runtime import BIN, ENV, NAMES, abi, active, database, execute, fingerprint, packed
from releases import require

MODELS={'nano':'jesdga/Mistral-5-Nano-Basalt','stq':'jesdga/Muse-Glimmer-1.5-Basalt'}
SCENARIO='literal-count-v2'


def trial(db,client,model,method,ok,ms,calls,tools,inp,out,size,env):
    with db:
        db.execute('INSERT INTO trials VALUES(unixepoch(),?,?,?,?,?,?,?,?,?,?,?,?)',
                   (client,model,SCENARIO,method,int(ok),round(ms,2),calls,tools,inp,out,size,env))
        db.execute('DELETE FROM trials WHERE rowid <= (SELECT max(rowid)-2000 FROM trials)')


def compare(samples):
    """Compare like-for-like successful runs, never count failed latency as a speedup."""
    summary={}
    for name, results in samples.items():
        passed=[x for x in results if x['verified']]
        row={'rounds':len(results),'verified':len(passed)}
        for key in ('ms','bytes','calls','input_tokens','output_tokens','end_to_end_ms'):
            values=[x.get(key) for x in passed]
            if values and None not in values:
                row['median_'+key]=round(statistics.median(values),2)
        summary[name]=row
    before,after=summary['direct'],summary['skill']
    if not all(r['verified']==r['rounds'] for r in (before,after)):
        return {'methods':summary,'outcome':'incomplete','reduction_pct':{}}
    reduction={key[7:]:round(100*(1-after[key]/value),2)
               for key,value in before.items() if key.startswith('median_') and value and key in after}
    return {'methods':summary,'outcome':'verified','before':'direct','after':'skill','reduction_pct':reduction}


def sample(db, rounds, model=None):
    require(1<=rounds<=10,'expected 1-10 rounds')
    env=abi()
    samples={'direct':[],'helper':[],'skill':[]}
    with tempfile.TemporaryDirectory() as temp, closing(database(Path(temp)/'state')) as scratch:
        root=Path(temp).resolve()/'repo'
        root.mkdir()
        subprocess.run(['/usr/bin/git','init','-q'],cwd=root,env=ENV,check=True,timeout=4)
        paths={f'group-{i}.json' for i in range(8)}
        for i,path in enumerate(sorted(paths)):
            (root/path).write_text(json.dumps({'retryBudget':i,'fallbackMode':'auto','label':'a'*128}))
        terms=['retryBudget','fallbackMode','retryBudget']
        for name in NAMES:
            row=active(db,name)
            require(row and row['abi']==env,'inactive or incompatible runtime')
            scratch.execute('INSERT INTO releases VALUES(?,?,?,?,?)',tuple(row))
            scratch.execute('INSERT INTO active VALUES(?,?)',(name,row['version']))
        scratch.commit()
        for n in range(rounds):
            # Alternate order to avoid measuring only one method with cold filesystem caches.
            for method in (list(samples) if n%2==0 else list(reversed(samples))):
                start=time.monotonic()
                if method=='direct':
                    results=[subprocess.check_output([RG,'--no-config','-nF','--',t,'.'],
                               cwd=root,env=ENV,timeout=5) for t in terms]
                    raw=b''.join(results).decode()
                elif method=='helper':
                    raw=subprocess.check_output([str(BIN/'agent-evidence'),*terms],cwd=root,env=ENV,timeout=10).decode()
                else:
                    raw=packed(execute(scratch,root,[dict(skill='evidence',args=terms)]))
                ms=(time.monotonic()-start)*1000
                if method=='direct':
                    ok=all({line.split(':',1)[0].removeprefix('./') for line in r.decode().splitlines()}==paths for r in results)
                else:
                    obj=json.loads(raw)
                    evidence=obj if method=='helper' else obj['results'][0]
                    ok=(obj['status']=='complete' and evidence['hits_by_term']==[8,8]
                        and {p for p,line,ix in evidence['rows'] if line==1 and ix==[0,1]}==paths)
                calls=3 if method=='direct' else 1
                size=len(raw.encode())
                trial(db,'manual','none',method,ok,ms,0,calls,0,0,size,env)
                require(ok,'incorrect benchmark output')
                metric=dict(ms=ms,bytes=size,calls=calls,verified=ok)
                if model and method!='helper':
                    answer=model_test(db,model,method,raw)
                    metric.update(verified=answer['outcome']=='verified',input_tokens=answer['input_tokens'],
                                  output_tokens=answer['output_tokens'],end_to_end_ms=ms+answer['elapsed_ms'])
                samples[method].append(metric)
    result=compare(samples)
    if model:
        result['model']=model
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def model_test(db,model,method,evidence):
    # Operator opt-in. Use only the existing named local endpoint and its env credential.
    cfg=tomllib.loads((Path.home()/'.vibe/config.toml').read_text())
    provider=next(p for p in cfg.get('providers',[]) if p['name']=='litellm')
    base=provider['api_base'].rstrip('/')
    url=urllib.parse.urlsplit(base)
    require(url.scheme=='https' and not (url.username or url.password or url.query or url.fragment)
            and set(cfg.get('allowed_models',[]))==set(MODELS.values()),'unexpected provider config')
    key=os.environ.get('LITELLM_API_KEY')
    require(bool(key),'missing LITELLM_API_KEY')
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    question=('How many distinct files have both retryBudget and fallbackMode? '
              'For indexed matches these terms have indices 0 and 1. Return the integer only.\\n'+evidence)
    payload={'model':MODELS[model],'messages':[{'role':'user','content':question}],
             'max_tokens':512,'temperature':0,'reasoning_effort':'low','stream':False}
    request=urllib.request.Request(base+'/chat/completions',data=packed(payload).encode(),
           headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
    start=time.monotonic()
    ok=False
    usage={}
    size=0
    try:
        with opener.open(request,timeout=30) as response:
            body=json.loads(response.read(1024*1024))
        answer=body['choices'][0]['message']['content']
        size=len((answer or '').encode())
        ok=(answer or '').strip()=='8'
        usage=body.get('usage') or {}
        outcome='verified' if ok else 'wrong_or_incomplete'
    except urllib.error.HTTPError as exc:
        outcome=f'http_{exc.code}'
    except (OSError,ValueError,KeyError,IndexError,TypeError):
        outcome='unavailable_or_bad_response'
    ms=round((time.monotonic()-start)*1000,2)
    trial(db,'manual',model,'synthesis-'+method,ok,ms,1,0,usage.get('prompt_tokens'),usage.get('completion_tokens'),
          size,fingerprint([base,MODELS,abi()]))
    return dict(model=model,outcome=outcome,elapsed_ms=ms,input_tokens=usage.get('prompt_tokens'),
                output_tokens=usage.get('completion_tokens'))


def report(db):
    rows=[dict(r) for r in db.execute('''SELECT client,name,version,count(*) AS runs,
        sum(outcome='complete') AS completed,sum(outcome='partial') AS partial,
        sum(outcome='blocked') AS blocked,sum(outcome='invalid') AS invalid,
        sum(outcome='no_matches') AS empty,round(avg(elapsed_ms),2) AS mean_ms,
        sum(hits) AS cache_hits,sum(reused) AS deduplicated,sum(steps) AS steps,
        sum(output_bytes) AS bytes FROM runs GROUP BY client,name,version''')]
    trial_rows=[dict(r) for r in db.execute('''SELECT client,scenario,method,model,environment,count(*) AS attempts,
        sum(ok) AS verified,round(avg(elapsed_ms),2) AS mean_ms,sum(calls) AS calls,sum(tools) AS tools,
        sum(input_tokens) AS input_tokens,sum(output_tokens) AS output_tokens,round(avg(output_bytes)) AS mean_bytes
        FROM trials GROUP BY client,scenario,method,model,environment''')]
    # Never change routing. Compare only identical measured workloads and environments.
    advice=[]
    groups={}
    for r in trial_rows:
        if r['scenario']==SCENARIO:
            groups.setdefault((r['method'],r['environment']),[]).append(r)
    for (method,env),samples in groups.items():
        if method in ('synthesis-direct','synthesis-skill') and len(samples)==2 and all(r['attempts']>=5 for r in samples):
            winner=max(samples,key=lambda r:(r['verified']/r['attempts'],-r['mean_ms']))
            if winner['verified']==winner['attempts']:
                advice.append(dict(scenario=SCENARIO,method=method,model=winner['model'],environment=env))
    workflow=None
    identity=abi()
    methods=[r for m in ('direct','helper','skill') for r in groups.get((m,identity),[])]
    if len(methods)==3 and all(r['attempts']>=5 and r['attempts']==r['verified'] for r in methods):
        workflow={'scenario':SCENARIO,'lowest_latency':min(methods,key=lambda r:r['mean_ms'])['method'],
                  'smallest_output':min(methods,key=lambda r:r['mean_bytes'])['method']}
    return dict(workflows=rows,trials=trial_rows,model_recommendations=advice,workflow_recommendation=workflow)
