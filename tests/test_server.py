import os, sys, unittest, tempfile, sqlite3
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'server'))

class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        with sqlite3.connect(tmp.name+'/jobs.db') as db:
            db.execute('CREATE TABLE jobs(id TEXT PRIMARY KEY,status TEXT,payload TEXT,result TEXT,error TEXT,attempts INTEGER,created REAL)')
            db.execute("INSERT INTO jobs(id,status,payload) VALUES('old','queued','keep')")
        with patch.dict(os.environ, API_TOKEN='dummy', DATA_DIR=tmp.name):
            import app
        cls.api = app

    def test_migration(self):
        with self.api.db() as db:
            self.assertEqual(tuple(db.execute('SELECT payload,stage FROM jobs').fetchone()), ('keep',None))

    def scan(self, result):
        payload = dict(images=['dummy'],mode='Groceries',inventory=[dict(id='a',date='2026-12-25',dateType='printed')])
        with patch.object(self.api,'inspect',return_value=(['x'*50],[])), patch.object(self.api,'ask',return_value=result), patch.object(self.api,'unload'):
            return self.api.scan(payload,'test')

    def test_partial(self):
        result=self.scan(dict(items=[None,dict(name='Milk',existingId='a',date='fake',brand={},dateEvidenceId=True)],questions=[{}]))
        item=result['items'][0]
        self.assertEqual(item['name'],'Milk')
        self.assertEqual(item['date'],'2026-12-25')
        self.assertIsNone(item.get('brand'))
        self.assertTrue(all(isinstance(q,str) for q in result['questions']))

    def test_manual(self):
        for result in ([],dict(items=[dict(name=['bad'])]),dict(items='bad')):
            self.assertEqual(self.scan(result)['items'][0]['name'],'')

    def test_conflicting_candidates(self):
        import recognition
        from unittest.mock import Mock
        engine = Mock()
        engine.predict.return_value = [Mock(json={'res': {
            'rec_texts':['Best before'],
            'rec_polys':[[[2,2],[20,2],[20,10],[2,10]]]
        }})]
        image = recognition.jpeg(self.api.Image.new('RGB',(40,40)))
        with patch.object(recognition, '_engine', engine):
            _, evidence = recognition.inspect(image, Mock(side_effect=['12 May 2027','13 May 2027']))
        self.assertIsNone(evidence[0]['date'])
        self.assertEqual([c['date'] for c in evidence[0]['candidates']], ['2027-05-12','2027-05-13'])

    def test_model_switch(self):
        with patch.object(self.api.requests,'post') as post:
            post.return_value.json.return_value={'message':{'content':'{}'}}
            self.assertEqual(self.api.ask('extract',structured=True),{})
            body=post.call_args.kwargs['json']
            self.assertEqual(body['model'],self.api.TEXT_MODEL)
            self.assertEqual(body['format'],'json')
            self.assertFalse(body['think'])
            self.assertIn('/no_think',body['messages'][0]['content'])
            self.api.ask('read','image')
            self.assertEqual(post.call_args.kwargs['json']['model'],self.api.MODEL)
