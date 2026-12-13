import json, os, sys, unittest, tempfile, sqlite3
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
            db.execute('ALTER TABLE jobs ADD COLUMN stage TEXT')
            db.execute("INSERT INTO jobs VALUES('legacy','review','{}','{}',NULL,3,123,'Complete')")
            db.execute("INSERT INTO jobs(id,status,payload) VALUES('old','queued','keep')")
        with patch.dict(os.environ, API_TOKEN='dummy', DATA_DIR=tmp.name):
            import app
        cls.api = app

    def test_migration(self):
        with self.api.db() as db:
            self.assertEqual(tuple(db.execute("SELECT payload,stage FROM jobs WHERE id='old'").fetchone()), ('keep',None))

            legacy = db.execute("SELECT * FROM jobs WHERE id='legacy'").fetchone()
            self.assertEqual(tuple(legacy), ('legacy','review','{}','{}',None,3,123,'Complete',None,None))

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
            self.assertEqual(body['format']['properties']['items']['type'],'array')
            self.assertFalse(body['think'])
            self.assertIn('/no_think',body['messages'][0]['content'])
            self.api.ask('read','image')
            self.assertEqual(post.call_args.kwargs['json']['model'],self.api.MODEL)

    def test_dates(self):
        from recognition import parse_date
        for text, date in [
            ('The printed best-by date is 12/13/26.', '2026-12-13'),
            ('Packed 12/10/26','2026-12-10'),
            ('03 AUG 2027','2027-08-03'), ('August 3, 2027','2027-08-03'),
            ('Use by 2028-02-29.', '2028-02-29'), ('12/13/2026','2026-12-13')
        ]:
            self.assertEqual(parse_date(text), date)
        for text in [None, '11/23','13/12/26','2027-02-29','04/31/26','12/13/2?',
                     '12/13/26 or 2027-01-01','03 AUG 2022 or 2027','02-03-04']:
            self.assertIsNone(parse_date(text))

    def test_groceries(self):
        import recognition
        from unittest.mock import Mock
        def run(labels, readings, product):
            engine = Mock()
            lines = labels + ['Packaging text with the product name and package size']
            engine.predict.return_value = [Mock(json={'res':dict(
                rec_texts=lines,rec_polys=[[[2,2],[20,2],[20,10],[2,10]]]*len(lines))})]
            image = recognition.jpeg(self.api.Image.new('RGB',(40,40)))
            with patch.object(recognition,'_engine',engine), patch.object(self.api,'unload'), patch.object(
                    self.api,'ask',side_effect=readings+[dict(items=[product])]):
                return self.api.scan(dict(images=[image],mode='Groceries',inventory=[]),'test')

        kit = dict(name='Yakisoba Chicken Stir Fry Kit',brand='Kirkland',packageSize='3.44 lb',
                   quantity=1,dateEvidenceId=1)
        result = run(['Packed 12/10/26','Sell by 12/13/26'],['12/10/26']*2+['12/13/26']*2,kit)
        self.assertEqual(result['dateEvidence'][0]['dateType'],'packed-on')
        self.assertTrue(dict(**kit,date='2026-12-13',dateType='sell-by').items() <= result['items'][0].items())
        split = run(['Packed 12/10/26','Sell by'],['12/10/26']*2+['12/13/26']*2,
                    dict(kit, dateEvidenceId=0, existingId='invented'))
        self.assertEqual(split['warnings'], [])
        self.assertEqual(split['items'][0]['date'], '2026-12-13')
        self.assertEqual(split['items'][0]['printedDates'],
                         {'packed-on':'2026-12-10','sell-by':'2026-12-13'})
        conflict = run(['Sell by','Sell by'],['12/10/26']*2+['12/13/26']*2,kit)['items'][0]
        self.assertIsNone(conflict['date'])
        self.assertEqual(conflict['conflicts']['sell-by'], ['2026-12-10','2026-12-13'])
        spinach = dict(name='Organic spinach',brand='Green Wagon Farm',packageSize='5 oz',
                       quantity=1,dateEvidenceId=0)
        for label, raw in [('Harvested 11/23','11/23'),('Packed on','12/10/26'),('Harvested','11/23/26')]:
            item = run([label],[raw]*2,spinach)['items'][0]
            self.assertIsNone(item['date'])
            self.assertTrue(spinach.items() <= item.items())
        milk = dict(name='Almond milk',brand='Kirkland',packageSize='946 mL',dateEvidenceId=0,
                    storageInstructions='Refrigerate after opening',openedShelfLifeMin=7,openedShelfLifeMax=10)
        item = run(['Best by'],['03 AUG 2027']*2,milk)['items'][0]
        self.assertTrue(dict(**milk,date='2027-08-03',dateType='best-by').items() <= item.items())
        self.assertIsNone(run(['Best by'],['03 AUG 2022','03 AUG 2027'],milk)['items'][0]['date'])
        for packed in ('Packed on','PKD','Harvested','Pack date'):
            mixed = run(['Best by',packed+' 12/10/26'],['12/10/26']*4,milk)
            self.assertIsNone(mixed['items'][0]['date'])
            self.assertIsNone(run(['Best by'],[packed+' 12/10/26']*2,milk)['items'][0]['date'])
        sentence = 'The printed best-by date is 12/13/26.'
        self.assertEqual(run(['Best by'],[sentence]*2,milk)['items'][0]['date'],'2026-12-13')

    def test_retry_and_diagnostics(self):
        from unittest.mock import Mock
        def response(content):
            return Mock(ok=True,json=lambda:dict(message=dict(content=content),done_reason='stop',
                                                 prompt_eval_count=51,eval_count=179))
        private = 'dummy privateproduct '+('A'*500)
        for bad in [None, '{', json.dumps(dict(items=None)), '{"items":[null]}']:
            with patch.object(self.api,'inspect',return_value=([private],[])) as inspect, patch.object(
                    self.api,'unload'), patch.object(self.api.requests,'post',side_effect=[
                        response(bad),response(json.dumps([dict(name=private,brand=None,quantity={})]))
                    ]) as post, patch.dict(os.environ,LOG_RESPONSE_PREVIEW='1'), self.assertLogs(self.api.LOG,level='INFO') as logs:
                result = self.api.scan(dict(images=['dummy'],mode='Groceries',inventory=[]),'test')
            inspect.assert_called_once()
            self.assertEqual(post.call_count,2)
            body = post.call_args.kwargs['json']
            self.assertEqual(body['format'],'json')
            self.assertFalse(body['think'])
            self.assertIn('/no_think',body['messages'][0]['content'])
            self.assertEqual(result['items'][0]['name'],private)
            self.assertNotIn('quantity',result['items'][0])
            log = ' '.join(logs.output)
            self.assertIn('generated=179',log)
            self.assertNotRegex(log,'privateproduct|dummy|AAAAA')

    def test_review_recovery(self):
        api = self.api
        with api.db() as db:
            db.execute("INSERT INTO jobs(id,status,attempts,payload,result) VALUES('r','review',1,?,?)",
                       ('{"images":["photo"]}','{"items":[]}'))
        claim = api.claim_review('r',1)['claim']
        for fn in [lambda:api.claim_review('r',1),lambda:api.retry('r'),lambda:api.finish('r')]:
            with self.assertRaises(api.HTTPException): fn()
        api.release('r',api.ReviewLock(claim=claim))
        api.retry('r')
        self.assertEqual(api.photos('r'),['photo'])
        with self.assertRaises(api.HTTPException): api.retry('r')
        with self.assertRaises(api.HTTPException): api.claim_review('r',1)
        with api.db() as db:
            db.execute("UPDATE jobs SET status='review',attempts=2 WHERE id='r'")
        with self.assertRaises(api.HTTPException): api.claim_review('r',1)
        api.claim_review('r',2)
        with api.db() as db:
            db.execute("UPDATE jobs SET claim_until=0 WHERE id='r'")
        with self.assertRaises(api.HTTPException): api.retry('r')
        with self.assertRaises(api.HTTPException): api.claim_review('r',2)
        api.finish('r')
        with self.assertRaises(api.HTTPException): api.retry('r')

    def test_missing_name_retains_partial_details(self):
        result = self.scan({'items':[{'name':None,'brand':'Kirkland','packageSize':'946 mL'}]})
        self.assertEqual(result['items'][0]['brand'],'Kirkland')
        self.assertTrue(result['warnings'])

    def test_partial_fallback_and_default_logging(self):
        api = self.api
        partial = dict(items=[dict(brand='Private')],questions=['Check label'])
        with patch.dict(os.environ, LOG_RESPONSE_PREVIEW='0'), patch.object(
                api,'inspect',return_value=(['x'*50],[])), patch.object(api,'unload'), patch.object(
                api,'ask',side_effect=[partial,dict(items=[dict(name='Milk')])]), self.assertNoLogs(api.LOG,level='INFO'):
            api.diagnose({},'private','schema')
            result = api.scan(dict(images=['dummy'],mode='Groceries',inventory=[]),'test')
        self.assertEqual(result['items'][1]['brand'],'Private')
        self.assertIn('Check label',result['questions'])

    def test_failed_reprocessing_preserves_review_and_crops(self):
        previous = dict(items=[dict(name='Milk',dateEvidenceId=0)],dateEvidence=[dict(id=0,crop='sample')])
        manual = self.scan([])
        recovered = self.api.review_result(json.dumps(previous), manual)
        self.assertEqual(recovered['items'], previous['items'])
        self.assertEqual(recovered['dateEvidence'], previous['dateEvidence'])
        self.assertIn('previous review', recovered['warnings'][0])
        self.assertIs(self.api.review_result(None, manual), manual)

    def test_names_and_empty_matches(self):
        raw = dict(name='  FARM   ORGANIC SPINACH 5 oz ', brand='FARM', packageSize='5 oz')
        for ref in ('null','None','unknown','new',''):
            result = self.scan(dict(items=[dict(raw, existingId=ref)]))
            self.assertFalse(result['warnings'])
            item = result['items'][0]
            self.assertNotIn('checkMatch',item)
            self.assertEqual(item['name'],'Organic Spinach')
            self.assertEqual(item['originalName'],raw['name'].strip())

    def test_digest_and_immediate_dedup(self):
        from datetime import datetime, time
        import reminders
        sent = []
        schedule = reminders.Schedule(rows=[dict(key='a'*64, due='2026-12-13',
                                                urgent='2026-12-13', group='review')])
        self.api.sync_reminders(schedule)

        def tick(hour, send=sent.append):
            reminders.tick(self.api.db, datetime(2026,12,13,hour), send, time(9), True)

        def offline(message):
            raise RuntimeError('offline')

        with self.assertRaises(RuntimeError):
            tick(8, offline)
        tick(8)
        self.api.sync_reminders(schedule)
        tick(8)
        self.assertEqual(len(sent),1)
        tick(9)
        tick(10)
        self.assertEqual(len(sent),2)
        self.assertIn('1 to review', sent[-1])
        self.assertNotIn('a'*64, sent[-1])
        self.api.sync_reminders(reminders.Schedule(rows=[]))
