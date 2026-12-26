"""Run with /opt/homebrew/bin/python3 -B test_runtime.py; never operates on the user registry."""
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest

from runtime import ENV, NAMES, abi, activate, active, database, execute, install
from releases import describe, regression
from measure import compare, report, trial


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base=Path(tmp.name).resolve()
        self.root=base/'repo'
        self.root.mkdir()
        subprocess.run(['/usr/bin/git','init','-q'],cwd=self.root,env=ENV,check=True,timeout=4)
        self.db=database(base/'state')
        self.addCleanup(self.db.close)
        with self.db:
            for name in NAMES:
                install(self.db,name,2,abi(),1,'test')

    def test_cache_and_partial_recovery(self):
        first=self.root/'a.json'
        first.write_text('{"token":"never-record-the-value"}')
        jobs=[dict(skill='audit',args=['a.json','missing.toml'])]
        result=execute(self.db,self.root,jobs,session='test')
        self.assertEqual(result['results'][0]['pending'],['missing.toml'])
        (self.root/'missing.toml').write_text('x=1')
        second=execute(self.db,self.root,jobs,session='test')
        self.assertEqual((second['status'],second['hits']),('complete',1))
        first.write_text('{"token":"never-record-the-value",}')
        third=execute(self.db,self.root,jobs,session='test')
        self.assertEqual((third['status'],third['hits']),('invalid',1))
        self.assertEqual(execute(self.db,self.root,jobs,session='other')['hits'],0)
        stored=''.join(self.db.iterdump())
        for sensitive in ['never-record-the-value','missing.toml','a.json',str(self.root)]:
            self.assertNotIn(sensitive,stored)

    def test_candidate_not_auto_promoted_and_rollback(self):
        for i in range(4):
            (self.root/f'file{i}.json').write_text('{}')
        for index in [1,1,1,2,3]:
            execute(self.db,self.root,[dict(skill='audit',args=['file0.json',f'file{index}.json'])])
            if index==1:
                self.assertFalse(describe(self.db)['candidates'])
        self.assertEqual(describe(self.db)['candidates'][0]['workers'],1)
        self.assertEqual(active(self.db,'audit')['version'],1)
        with self.db:
            install(self.db,'audit',1,abi(),2,'isolated-test')
            activate(self.db,'audit',1,'rollback')
        self.assertEqual(active(self.db,'audit')['workers'],2)
        self.assertFalse(describe(self.db)['candidates'])
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute('DELETE FROM releases')

    def test_untrusted_jobs_and_stale_release(self):
        for job in [{'skill':'bash','args':['id']},{'skill':'audit','args':['x'],'exec':'id'},
                    {'skill':'evidence','args':['x']*33}]:
            with self.assertRaises(ValueError):
                execute(self.db,self.root,[job])
        result=execute(self.db,self.root,[{'skill':'audit','args':['../x.json']},{'skill':'audit','args':['a.json']}])
        self.assertEqual((result['status'],result['pending_jobs']),('blocked',[1]))
        with self.db:
            install(self.db,'audit',1,'incompatible',2,'isolated-test')
        with self.assertRaisesRegex(ValueError,'revalidate'):
            execute(self.db,self.root,[dict(skill='audit',args=['x.json'])])

    def test_comparison_reports_regressions_and_suppresses_failed_samples(self):
        samples = {'direct':[dict(verified=True, ms=10, bytes=100, calls=3)]*5,
                   'skill':[dict(verified=True, ms=15, bytes=10, calls=1)]*5}
        self.assertEqual(compare(samples)['reduction_pct'], {'ms':-50, 'bytes':90, 'calls':66.67})
        samples['skill'][0] = dict(verified=False,ms=1)
        self.assertEqual(compare(samples)['reduction_pct'], {})

    def test_composition_and_recommendation_evidence(self):
        regression(2)
        for model,ms in [('nano',100),('stq',90)]:
            for _ in range(4):
                trial(self.db,'manual',model,'synthesis-skill',True,ms,1,0,100,20,1,'fixture')
        self.assertFalse(report(self.db)['model_recommendations'])
        for model,ms in [('nano',100),('stq',90)]:
            trial(self.db,'manual',model,'synthesis-skill',True,ms,1,0,100,20,1,'fixture')
        self.assertEqual(report(self.db)['model_recommendations'][0]['model'],'stq')


if __name__=='__main__':
    unittest.main()
