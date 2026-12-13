import asyncio
from contextlib import closing
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid
from zoneinfo import ZoneInfo

from PIL import Image

SERVER = Path(__file__).resolve().parents[1] / 'server'
sys.path.insert(0, str(SERVER))
import inventory
import lifecycle
import migration
import reminders
from scripts import sqlite_snapshot


class Crash(BaseException):
    pass


def photo(color='green'):
    f = io.BytesIO()
    Image.new('RGB', (32, 32), color).save(f, 'JPEG')
    return base64.b64encode(f.getvalue()).decode()


class Server(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        env = patch.dict(os.environ, DATA_DIR=root.name, API_TOKEN='dummy', IMPORT_TOKEN='migrate',
                         DIGEST_ZONE='America/Detroit')
        env.start()
        self.addCleanup(env.stop)
        spec = importlib.util.spec_from_file_location('temporary_api', SERVER / 'app.py')
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        self.day = '2026-12-13'
        clock = patch.object(inventory, 'today', return_value=self.day)
        clock.start()
        self.addCleanup(clock.stop)
        self.identity = self.call('/capabilities')['inventoryId']

    def call(self, path, body=None, status=200, token='dummy', admin='migrate'):
        # Exercise ASGI routing, auth, Pydantic validation and response serialization.
        messages = []

        async def receive():
            return dict(type='http.request', body=json.dumps(body).encode() if body is not None else b'')

        async def send(message):
            messages.append(message)

        headers = [(b'content-type', b'application/json'), (b'authorization', ('Bearer ' + token).encode()),
                   (b'x-import-token', admin.encode())]
        scope = dict(type='http', path=path, method='GET' if body is None else 'POST',
                     headers=headers, query_string=b'', scheme='https', http_version='1.1')
        asyncio.run(self.api.app(scope, receive, send))
        data = json.loads(messages[-1]['body'])
        self.assertEqual(messages[0]['status'], status, data)
        return data

    def source(self, data):
        return {'source': base64.b64encode(json.dumps(data, indent=2).encode()).decode()}

    def stage(self, data):
        source = self.source(data)
        preview = self.call('/imports/preview', source)
        return self.call('/imports/commit', dict(source, id=preview['id']))

    def activate(self, data=None):
        data = data or {'items': []}
        receipt = self.stage(data)
        return self.call('/imports/' + receipt['id'] + '/activate', self.source(data))

    def mutate(self, **kw):
        return dict(inventoryId=self.identity, operation=uuid.uuid4().hex, **kw)

    def upload(self, color='green'):
        body = dict(id=str(uuid.uuid4()), images=[photo(color)], mode='Groceries', inventoryId=self.identity)
        self.call('/jobs', body, 202)
        return body

    def scan(self, *items):
        result = dict(items=list(items or [dict(name='Spinach', confidence='high')]), trackingStart=self.day)
        with patch.object(self.api, 'scan', return_value=result):
            self.assertTrue(self.api.process_one())

    def test_backup_import_replay_preserves_legacy_jobs_and_authority(self):
        self.call('/inventory', token='wrong', status=401)
        self.call('/inventory', status=409)
        data = dict(items=[dict(id='legacy', name='Milk', date='12/10', history=[{'custom': 123}],
                                extra={'date': None}, printedDates={'packed-on': '2026-12-10'})],
                    custom={'opaque': True}, appliedJobs=['previous', 'saved'])
        source = self.source(data)
        self.call('/imports/preview', source, 403, admin='dummy')
        with self.api.db() as c:
            c.execute("""INSERT INTO jobs(id,status,payload,result,attempts,created) VALUES
                         ('saved','review','{"images":["preserved"]}','{"items":[]}',1,1)""")
        staged = self.stage(data)
        self.assertTrue(staged['verified'])
        self.assertEqual(staged['uncertainDates'], ['legacy'])
        self.assertEqual((self.root/'backups'/staged['backup']).read_bytes(), base64.b64decode(source['source']))
        with closing(sqlite3.connect(self.root/'backups'/staged['databaseBackup'])) as db:
            self.assertEqual(db.execute('SELECT payload FROM jobs').fetchone()[0], '{"images":["preserved"]}')
        self.call('/inventory', status=409)
        self.call('/jobs/saved/finish', {}, 409)
        with self.assertRaises(self.api.HTTPException) as err:
            self.api.claim_review('saved',1)
        self.assertEqual(err.exception.status_code,409)
        self.call('/imports/commit', dict(self.source({'items': []}), id=staged['id']), 409)
        active = self.activate(data)
        self.assertEqual(active['status'], 'active')
        self.assertEqual(self.activate(data), active)
        self.assertEqual(self.call('/inventory/export'), data)
        self.assertEqual(self.call('/jobs'), [])
        self.assertEqual(self.call('/jobs/saved/photos'), ['preserved'])
        with self.assertRaises(self.api.HTTPException) as blocked:
            self.api.claim_review('saved',1)
        self.assertEqual(blocked.exception.status_code,409)
        self.call('/jobs/saved/release', {'claim':'legacy'}, 409)
        self.call('/jobs/saved/retry', {}, 409)
        self.call('/jobs/saved/finish', {}, 409)
        self.call('/reminders', {'rows': []}, 409)
        self.call('/jobs', dict(id=str(uuid.uuid4()), mode='Groceries', images=[photo()]), 409)
        self.call('/imports/preview', self.source({'items': []}), 409)
        self.call('/imports/' + staged['id'] + '/cancel', {}, 409)
        self.assertEqual(self.call('/inventory/export'), data)
        self.assertEqual(self.call('/jobs/saved/photos'), ['preserved'])

    def test_live_snapshot_restore_with_concurrent_writes_and_photos(self):
        data = dict(items=[dict(id='a', name='Turkey', date='2026-12-03', dateType='use-by',
                                printedDates={'packed-on':'2026-11-30','use-by':'2026-12-03'},
                                category='deli meat', storage='freezer', frozenDate='2026-12-01',
                                history=[{'action':'Frozen', 'source':{'external': True}}],
                                dateInfo={'frozenDate':{'source':'user'}}, other=[False, None, 42])],
                    future={'opaque':'keep'}, appliedJobs=['historic'])
        old = str(uuid.uuid4())
        self.call('/jobs',dict(id=old,images=[photo()],mode='Groceries'),202)
        self.scan()
        with self.api.db() as c:
            old_hash = migration.jobs_hash(c)
        self.activate(data)
        self.assertEqual(self.call('/inventory/export'),data)
        with self.api.db() as c:
            self.assertEqual(migration.jobs_hash(c),old_hash)
        photos = self.call('/jobs/'+old+'/photos')
        queued = self.upload('blue')
        source = self.root/'jobs.db'
        for mode in ('delete','wal'):
            with self.subTest(mode=mode), self.api.db() as writer:
                self.assertEqual(writer.execute('PRAGMA journal_mode='+mode).fetchone()[0], mode)
                writer.execute('PRAGMA wal_autocheckpoint=0')
                writer.execute("INSERT INTO reminder_sent VALUES(?,?)",(mode,self.day))
                writer.commit()
                writer.execute("UPDATE inventory_items SET doc='{}'")
                writer.execute("UPDATE jobs SET payload=NULL")
                backup = self.root/(mode+'.sqlite')
                summary = sqlite_snapshot.snapshot(source,backup)
                writer.rollback()
                self.assertEqual(summary,sqlite_snapshot.verify(backup))
                self.assertEqual(summary['mode'],'server')
                with self.assertRaises(FileExistsError):
                    sqlite_snapshot.snapshot(source,backup)
                restored = self.root/mode
                restored.mkdir()
                copy = sqlite_snapshot.snapshot(backup,restored/'jobs.db')
                self.assertEqual(copy['rows'],summary['rows'])
                with patch.object(self.api,'ROOT',str(restored)):
                    self.api.recover()
                    self.assertEqual(self.call('/inventory/export'),data)
                    self.assertEqual(self.call('/jobs/'+old+'/photos'),photos)
                    self.assertTrue(self.call('/jobs/'+queued['id']+'/photos'))
                    with self.api.db() as c:
                        self.assertTrue(c.execute("SELECT 1 FROM reminder_sent WHERE event=?",(mode,)).fetchone())
                    self.scan(dict(name='Beans',confidence='high'))
                    self.assertEqual(self.call('/inventory/export')['appliedJobs'],['historic',queued['id']])
                    self.assertFalse(self.api.process_one())

    def test_server_review_preserves_unknown_fields_and_rejects_missing_or_stale_matches(self):
        old = dict(id='a',name='Milk',brand='A',notes='recent',quantity='2',
                   dateType='sell-by',date=self.day,extra={'key':42})
        self.activate(dict(items=[old],appliedJobs=['old']))
        job = self.upload()['id']
        self.scan(dict(name='Milk',notes='stale',quantity=10,brand='B',existingId='a'))
        path = '/jobs/'+job+'/resolve'
        request = self.mutate(attempt=1,proposal=0,outcome='match',itemId='a',version=1,
                              changes={'brand':'corrected','sell-by':'2026-12-16'})
        self.call(path,dict(request,itemId='missing'),404)
        self.call('/inventory/a/actions',self.mutate(action='Corrected',version=1,changes={'notes':'newer'}))
        self.call(path,request,409)
        self.call(path,dict(request,version=2,changes={'name':''}),422)
        self.assertEqual(self.call('/jobs')[0]['resolved'],[])
        self.call(path,dict(request,version=2))
        result = self.call('/inventory/export')
        self.assertEqual(result['appliedJobs'],['old',job])
        updated = result['items'][0]
        for k,v in dict(old,notes='newer',date='2026-12-16',brand='corrected').items():
            self.assertEqual(updated[k],v)

    def test_notification_retry_window_and_default_detroit_digest(self):
        self.activate(dict(items=[dict(id='a',name='Milk')]))
        sent = []
        zone = ZoneInfo('America/Detroit')
        for month,day,utc_hour in [(3,7,14),(3,8,13),(10,31,13),(11,1,14)]:
            now = datetime(2026,month,day,utc_hour,tzinfo=ZoneInfo('UTC')).astimezone(zone)
            count = len(sent)
            reminders.tick(self.api.db,now.replace(hour=8,minute=59),sent.append,time(9),False)
            self.assertEqual(len(sent),count)
            self.assertEqual(now.hour,9)
            with self.assertRaises(RuntimeError):
                reminders.tick(self.api.db,now,lambda m: (_ for _ in ()).throw(RuntimeError()),time(9),False)
            reminders.tick(self.api.db,now,sent.append,time(9),False)
            self.api.recover()
            reminders.tick(self.api.db,now,sent.append,time(9),False)
            self.assertEqual(len(sent),count+1)
        def ambiguous(message):
            sent.append(message)
            raise reminders.requests.ReadTimeout()
        now = datetime(2026,12,13,9,tzinfo=zone)
        with self.assertRaises(reminders.requests.ReadTimeout):
            reminders.tick(self.api.db,now,ambiguous,time(9),False)
        self.api.recover()
        reminders.tick(self.api.db,now,sent.append,time(9),False)
        self.assertEqual(len(sent),5)

    def test_import_legacy_writer_with_lost_finish(self):
        legacy = Path(__file__).with_name('legacy-vault.js')
        data = json.loads(subprocess.check_output(['node', str(legacy)]))
        with self.api.db() as c:
            c.execute("""INSERT INTO jobs(id,status,claim,attempts,result,payload)
                         VALUES('old-job','review','legacy',1,'{"items":[{"name":"Milk"}]}','{"images":["stored"]}')""")
        self.activate(data)
        self.assertEqual(self.call('/inventory/export'),data)
        self.assertEqual(self.call('/jobs'),[])
        self.assertEqual(self.call('/jobs/old-job/photos'),['stored'])
        self.call('/jobs/old-job/resolve',self.mutate(outcome='new',proposal=0,attempt=1,revision=1),409)
        self.assertEqual(self.call('/inventory/export')['items'][0]['id'],'old-job-0')

    def test_blocked_import_and_cancel(self):
        for items in [[{'id':'x'}, {'id':'x'}], [{}], [{'id':1}]]:
            self.call('/imports/preview', self.source(dict(items=items)), 422)
        data = {'items': [{'id':'1', 'name':'Soup'}]}
        staged = self.stage(data)
        base = '/imports/' + staged['id']
        with self.api.db() as c:
            c.execute("UPDATE inventory_items SET doc='{}'")
        self.call(base + '/activate', self.source(data), 409)
        self.call(base + '/cancel', {})
        self.assertEqual(self.call('/capabilities')['mode'], 'vault')
        self.activate(data)
        self.assertEqual(self.call('/inventory/export'), data)

    def test_stale_preview_and_interrupted_staging(self):
        source = self.source(dict(items=[dict(id='old',name='Milk')],custom='keep'))
        preview = self.call('/imports/preview',source)
        self.call('/jobs',dict(id=str(uuid.uuid4()), images=[photo()], mode='Groceries'),202)
        self.call('/imports/commit', dict(source,id=preview['id']),409)
        fresh = self.call('/imports/preview',source)
        path = self.root / 'backups' / fresh['backup']
        path.write_bytes(b'corrupt')
        self.call('/imports/commit', dict(source,id=fresh['id']),409)
        preview = self.call('/imports/preview',source)
        self.assertNotEqual(fresh['backup'],preview['backup'])
        with patch.object(migration,'verify',side_effect=Crash), self.assertRaises(Crash):
            with self.api.db() as c:
                migration.advance(c,preview['id'],source['source'])
        with self.api.db() as c:
            self.assertEqual(inventory.state(c)['mode'],'vault')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM inventory_items').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],1)
        self.call('/imports/commit',dict(source,id=preview['id']))
        self.assertFalse(self.api.process_one())
        self.call('/imports/'+preview['id']+'/activate',source)
        self.scan()
        self.assertEqual(len(self.call('/inventory/export')['items']),1)
        self.assertEqual(self.call('/jobs')[0]['status'],'review')

    def test_reprocess_cannot_apply_partial_results_twice(self):
        self.activate()
        job = self.upload()['id']
        self.scan(dict(name='Spinach',confidence='unknown'))
        path = '/jobs/' + job
        body = self.mutate(attempt=1)
        self.call(path+'/reprocess',body)
        self.scan(dict(name='Spinach',confidence='high'))
        self.call(path+'/resolve',self.mutate(attempt=1,proposal=0,outcome='new',revision=1),409)
        self.assertEqual(self.call('/clarifications')[0]['question']['key'],'storage')
        self.assertEqual(len(self.call('/inventory/export')['items']),1)

    def test_same_version_replay_is_serialized(self):
        self.activate(dict(items=[dict(id='a',name='Food')]))
        request = self.mutate(action='Freeze today',version=1)
        with ThreadPoolExecutor(2) as executor:
            receipts = list(executor.map(lambda _: self.call('/inventory/a/actions',request),range(2)))
        self.assertEqual(receipts[0],receipts[1])
        view = self.call('/inventory/a')
        self.assertEqual(view['version'],2)
        self.assertEqual(len(view['item']['history']),1)
        self.call('/inventory/a/actions',dict(request,action='Consumed'),409)

    def test_historical_work_never_auto_applies(self):
        job = str(uuid.uuid4())
        self.call('/jobs', dict(id=job, mode='Groceries', images=[photo()]), 202)
        self.scan()
        self.assertEqual(self.call('/jobs')[0]['status'], 'review')
        self.activate()
        self.assertEqual(self.call('/inventory')['items'], [])
        q = self.call('/clarifications')[0]
        self.assertEqual(q['job'], job)
        self.assertTrue(self.call('/jobs/' + job + '/photos'))

    def test_closed_client_end_to_end(self):
        self.activate()
        body = self.upload()
        self.call('/jobs', body, 202)
        self.call('/jobs', dict(body, mode='Fridge scan'), 409)
        with patch.object(self.api, 'inspect', return_value=(['Fresh organic spinach '*4], [])), \
                patch.object(self.api, 'unload'), patch.object(self.api, 'ask',
                    return_value=dict(items=[dict(name='Spinach', confidence='high')])):
            self.assertTrue(self.api.process_one())
        # No client request between upload and dispatch.
        with self.api.db() as c:
            self.assertEqual(c.execute('SELECT status FROM jobs').fetchone()[0], 'done')
            self.assertEqual(c.execute("SELECT COUNT(*) FROM clarifications WHERE state='open'").fetchone()[0], 1)
        sent = []
        reminders.tick(self.api.db, datetime(2026,12,13,9), sent.append, time(9), False)
        self.assertIn('1 to clarify', sent[0])
        self.assertNotIn('Spinach', sent[0])
        self.assertEqual(self.call('/inventory/export')['appliedJobs'], [body['id']])
        self.assertTrue(self.call('/jobs/' + body['id'] + '/photos'))
        q = self.call('/clarifications')[0]
        answer = self.mutate(version=1, answer='refrigerator')
        path = '/clarifications/' + q['id'] + '/answer'
        self.assertEqual(self.call(path, answer), self.call(path, answer))
        self.call(path, dict(answer, answer='freezer'), 409)
        self.assertEqual(self.call('/clarifications'), [])
        self.assertEqual(self.call('/inventory')['items'][0]['item']['reminderDate'], '2026-12-16')
        self.upload()
        self.scan(dict(name='Other product',confidence='high'))
        self.assertEqual(len(self.call('/inventory')['items']), 1)
        self.assertEqual(len(self.call('/jobs')), 1)

    def test_crashes_before_during_and_after_transaction(self):
        self.activate()
        body = self.upload()
        with patch.object(self.api, 'scan', side_effect=Crash), self.assertRaises(Crash):
            self.api.process_one()
        self.api.recover()
        for point in ('complete', 'finish_decisions'):
            with patch.object(inventory, point, side_effect=Crash), self.assertRaises(Crash):
                self.scan()
            self.assertEqual(self.call('/inventory')['items'], [])
            self.assertEqual(self.call('/clarifications'), [])
            self.api.recover()
        self.scan()
        self.api.recover()
        self.assertFalse(self.api.process_one())
        with self.api.db() as c:
            inventory.complete(c, body['id'], 4, {'items':[]})
        self.assertEqual(len(self.call('/inventory')['items']), 1)
        self.assertEqual(self.call('/inventory/export')['appliedJobs'], [body['id']])

    def test_mixed_batch_and_stale_review(self):
        self.activate()
        job = self.upload()['id']
        self.scan(dict(name='Spinach', confidence='high'), dict(name='Milk', confidence='unknown'))
        self.assertEqual(self.call('/jobs')[0]['resolved'], [0])
        path = '/jobs/' + job
        self.call(path + '/reprocess', self.mutate(attempt=1), 409)
        revision = self.call('/inventory')['revision']
        body = self.mutate(attempt=1, proposal=1, outcome='new', revision=revision)
        self.call(path + '/resolve', dict(body, revision=revision-1), 409)
        self.call(path + '/resolve', dict(body, proposal=0), 409)
        self.assertTrue(self.call(path + '/resolve', body)['done'])
        self.assertTrue(self.call(path + '/resolve', body)['done'])
        self.assertEqual(len(self.call('/inventory')['items']), 2)

    def test_concurrent_edits_and_undo(self):
        self.activate({'items':[{'id':'other','name':'Soup','custom':123}]})
        item = self.upload()['id'] + '-0'
        self.scan()
        path = '/inventory/' + item + '/actions'
        self.call('/inventory/other/actions', self.mutate(action='Opened today',version=1))
        undo = self.mutate(action='Undo intake', version=1)
        self.call(path, undo)
        self.assertFalse(self.call('/inventory/' + item)['active'])
        self.assertEqual(self.call('/inventory/other')['item']['openedDate'], self.day)
        self.call(path, self.mutate(action='Restore', version=2))
        def edit(name):
            try:
                self.call(path, self.mutate(action='Corrected', changes={'name':name},version=3))
                return True
            except AssertionError as error:
                self.assertIn('409', str(error))
                return False
        with ThreadPoolExecutor(2) as executor:
            self.assertEqual(sum(executor.map(edit, ['A','B'])), 1)
        self.call(path, self.mutate(action='Undo intake', version=1), 409)
        self.call(path, self.mutate(action='Undo intake', version=4), 409)
        self.assertEqual(self.call('/inventory/' + item)['version'], 4)

    def test_digest_dst_restart_and_snooze(self):
        self.activate({'items':[{'id':'x','name':'Milk'}]})
        sent = []
        zone = ZoneInfo('America/Detroit')
        for now in [datetime(2026,3,8,1,59),datetime(2026,3,8,3),datetime(2026,3,8,3,5)]:
            reminders.tick(self.api.db, now.replace(tzinfo=zone), sent.append, time(2,30), False)
        self.assertEqual(len(sent),1)
        for fold in [0,1]:
            self.api.recover()
            now = datetime(2026,11,1,1,30,fold=fold,tzinfo=zone)
            reminders.tick(self.api.db, now, sent.append, time(1,30), False)
        self.assertEqual(len(sent),2)
        self.call('/inventory/x/actions', self.mutate(action='Remind me later',version=1))
        reminders.tick(self.api.db, datetime(2026,12,13,9),sent.append,time(9),False)
        self.assertEqual(len(sent),2)

    def test_automatic_intake_does_not_increase_similar_quantities(self):
        self.activate()
        item = {'name':'Chicken Yakisoba', 'confidence':'high', 'dateType':'sell-by',
                'date':self.day, 'printedDates':{'sell-by':self.day, 'packed-on':'2026-12-10'}}
        self.upload()
        self.scan(item)
        second = self.upload('orange')
        self.scan(item, item)
        data = self.call('/inventory/export')
        self.assertEqual(len(data['items']),1)
        entry = data['items'][0]
        self.assertEqual(entry['quantity'],'1')
        self.assertEqual(entry['printedDates'],item['printedDates'])
        self.assertTrue(self.call('/inventory')['items'][0]['canUndo'])
        path = '/jobs/' + second['id'] + '/resolve'
        self.call(path, self.mutate(attempt=1, proposal=0, outcome='match',itemId=entry['id'],version=1))
        self.call(path, self.mutate(attempt=1, proposal=1, outcome='skip'))
        self.assertEqual(self.call('/inventory/export')['items'][0]['quantity'],'1')
        self.assertFalse(self.call('/inventory')['items'][0]['canUndo'])

    def test_live_inventory_replaces_projection_and_consumption_cancels(self):
        self.call('/reminders', {'rows':[dict(key='a'*64, due=self.day,group='review')]})
        self.activate()
        self.upload()
        self.scan()
        sent = []
        now = datetime(2026,12,13,9)
        x = self.call('/inventory')['items'][0]
        self.call('/inventory/' + x['item']['id'] + '/actions', self.mutate(version=1,action='Consumed'))
        reminders.tick(self.api.db,now,sent.append,time(9),False)
        self.assertEqual(sent,[])

    def test_crash_after_send_does_not_duplicate_digest(self):
        self.activate({'items':[{'id':'x','name':'Milk'}]})
        sent = []
        def delivered(message):
            sent.append(message)
            raise Crash()
        now = datetime(2026,12,13,9)
        with self.assertRaises(Crash):
            reminders.tick(self.api.db,now,delivered,time(9),False)
        self.api.recover()
        reminders.tick(self.api.db,now,sent.append,time(9),False)
        self.assertEqual(len(sent),1)


class Lifecycle(unittest.TestCase):
    day = '2026-12-13'

    def change(self, item, action, **changes):
        return lifecycle.transition(item,action,self.day,changes)

    def test_legacy_dates_survive_freezing_unknown_history_and_thawing(self):
        food = dict(id='a',name='Deli turkey',storage='refrigerator',date='2026-10-15',dateType='use-by',custom=17)
        unknown = self.change(food,'Already frozen')
        self.assertIn('frozenDate',[q['key'] for q in lifecycle.evaluate(unknown,self.day)['questions']])
        frozen = self.change(unknown,'Corrected',frozenDate='2026-09-30',opened='no')
        self.assertEqual(frozen['printedDates']['use-by'],food['date'])
        self.assertEqual(frozen['custom'],17)
        self.assertEqual(frozen['reminderDate'],'2026-10-30')
        started = self.change(frozen,'Start thawing')
        self.assertEqual(started['storage'],'refrigerator')
        self.assertEqual(started['thawingDate'],self.day)
        thawed = self.change(started,'Fully thawed')
        self.assertEqual(thawed['thawedDate'],self.day)
        self.assertEqual(thawed['date'],food['date'])
        self.assertEqual(lifecycle.evaluate(thawed,self.day)['group'],'Use soon')
        self.assertEqual(len(thawed['history']),4)

    def test_unknown_and_skipped_freezing_history_do_not_suggest_use_or_thaw(self):
        item = dict(name='Turkey',storage='refrigerator',thawedDate=self.day,opened='no')
        for raw in [item, dict(item,skipped=['frozenDate'])]:
            view = lifecycle.evaluate(raw,self.day)
            self.assertEqual(view['group'],'Needs clarification')
            self.assertIn('history unclear',view['item']['reminderReason'])
            self.assertTrue(any(r['kind']=='safety' for r in view['reminders']))
        skipped = dict(name='Soup',category='leftovers',storage='freezer',
                       frozenDate='2026-09-01',skipped=['cookedDate'])
        self.assertNotIn('thaw',[r['kind'] for r in lifecycle.evaluate(skipped,self.day)['reminders']])

    def test_opening_snooze_corrections_and_restore(self):
        x = self.change(dict(name='Deli turkey',storage='refrigerator'),'Opened today')
        self.assertEqual(x['reminderDate'],'2026-12-16')
        corrected = self.change(x,'Corrected',openedDate='2026-12-09')
        later = self.change(corrected,'Remind me later')
        self.assertEqual(later['reminderDate'],'2026-12-14')
        self.assertIsNone(lifecycle.evaluate(later,self.day)['group'])
        gone = self.change(later,'Consumed')
        self.assertIsNone(gone['reminderDate'])
        self.assertEqual(self.change(gone,'Restore')['reminderDate'],'2026-12-12')

    def test_spinach_tracking_start_is_not_purchase(self):
        spinach = dict(name='Organic spinach',trackingStart=self.day)
        pending = lifecycle.evaluate(spinach,self.day)
        self.assertEqual([q['key'] for q in pending['questions']],['storage'])
        self.assertIsNone(pending['item']['estimatedFreshness'])
        x = self.change(spinach,'Move to refrigerator')
        self.assertNotIn('purchaseDate',x)
        self.assertEqual(x['estimatedFreshness']['from'],'2026-12-16')
        self.assertEqual(x['estimatedFreshness']['to'],'2026-12-18')
        self.assertEqual(lifecycle.evaluate(x,self.day)['questions'],[])

    def test_material_questions_ignore_optional_fields(self):
        x = dict(name='MILK',storage='refrigerator',openedShelfLifeMin=7,conflicts={'best-by':['2026-12-01',self.day]})
        self.assertEqual([q['key'] for q in lifecycle.evaluate(x,self.day)['questions']],['opened','best-by'])
        y = self.change(x,'Corrected',**{'best-by':self.day,'opened':'no'})
        self.assertEqual(lifecycle.evaluate(y,self.day)['questions'],[])
        self.assertEqual(y['reminderDate'],'2026-12-12')

    def test_cooking_time_retained_across_freeze_and_thaw(self):
        meal = dict(name='Soup',category='leftovers',storage='refrigerator')
        self.assertEqual(lifecycle.evaluate(meal,self.day)['questions'][0]['key'],'cookedDate')
        frozen = self.change(dict(meal,cookedDate='2026-12-08'),'Freeze today')
        self.assertNotIn('thaw',[r['kind'] for r in lifecycle.evaluate(frozen,self.day)['reminders']])
        thawed = lifecycle.transition(frozen,'Fully thawed','2026-12-20')
        self.assertEqual(thawed['reminderDate'],'2026-12-11')
        self.assertEqual(thawed['cookedDate'],'2026-12-08')
