"""Inventory transactions. Mutating callers hold BEGIN IMMEDIATE."""
import hashlib
import json
import os
import re
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException
import lifecycle as rules


def initialize(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS inventory_state(
      singleton INTEGER PRIMARY KEY CHECK(singleton=1), inventory_id TEXT UNIQUE,
      mode TEXT NOT NULL, revision INTEGER NOT NULL, schema_version INTEGER,
      rules_version INTEGER, extras TEXT, import_id TEXT);
    CREATE TABLE IF NOT EXISTS inventory_items(
      id TEXT PRIMARY KEY, version INTEGER NOT NULL, archived INTEGER NOT NULL, doc TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS inventory_events(
      item TEXT REFERENCES inventory_items(id), version INTEGER, action TEXT, operation TEXT,
      day TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, changes TEXT, PRIMARY KEY(item,version));
    CREATE TABLE IF NOT EXISTS applied_jobs(
      id TEXT PRIMARY KEY, attempt INTEGER, source TEXT, items TEXT);
    CREATE TABLE IF NOT EXISTS clarifications(
      id TEXT PRIMARY KEY, item TEXT REFERENCES inventory_items(id), version INTEGER,
      job TEXT, proposal INTEGER, question TEXT, state TEXT, answer TEXT);
    CREATE INDEX IF NOT EXISTS question_owner ON clarifications(item,state);
    CREATE TABLE IF NOT EXISTS operations(
      id TEXT PRIMARY KEY, digest TEXT NOT NULL, response TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS imports(
      id TEXT PRIMARY KEY, digest TEXT, jobs_hash TEXT, receipt TEXT, status TEXT);
    CREATE TABLE IF NOT EXISTS submissions(
      job TEXT PRIMARY KEY REFERENCES jobs(id), digest TEXT, eligible INTEGER);
    CREATE TABLE IF NOT EXISTS photo_hashes(
      job TEXT REFERENCES jobs(id), digest TEXT, PRIMARY KEY(job,digest));
    CREATE INDEX IF NOT EXISTS photo_match ON photo_hashes(digest);
    CREATE TABLE IF NOT EXISTS decisions(
      job TEXT REFERENCES jobs(id), proposal INTEGER, attempt INTEGER, outcome TEXT,
      item TEXT REFERENCES inventory_items(id), PRIMARY KEY(job,proposal));
    """)
    c.execute("INSERT OR IGNORE INTO inventory_state VALUES(1,?,'vault',0,1,1,'{}',NULL)",
              (str(uuid.uuid4()),))


def today():
    return datetime.now(ZoneInfo(os.getenv('DIGEST_ZONE', 'America/Detroit'))).date().isoformat()


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else encode(value).encode()).hexdigest()


def state(c):
    return c.execute('SELECT * FROM inventory_state').fetchone()


def check(condition, message, code=409):
    if not condition:
        raise HTTPException(code, message)


def require(c, mode='server'):
    check(state(c)['mode'] == mode, 'Inventory ownership changed. Refresh or complete migration.')


def bump(c):
    c.execute('UPDATE inventory_state SET revision=revision+1')


def operation(c, path, body, apply):
    c.execute('BEGIN IMMEDIATE')
    require(c)
    check(body.inventoryId == state(c)['inventory_id'], 'Different inventory')
    fingerprint = digest([path, body.model_dump()])
    prior = c.execute('SELECT * FROM operations WHERE id=?', (body.operation,)).fetchone()
    if prior:
        check(prior['digest'] == fingerprint, 'Operation key reused with different data')
        return json.loads(prior['response'])
    try:
        result = apply()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    bump(c)
    result['revision'] = state(c)['revision']
    c.execute('INSERT INTO operations VALUES(?,?,?)', (body.operation, fingerprint, encode(result)))
    return result


def export(c):
    result = json.loads(state(c)['extras'])
    result['items'] = [json.loads(r[0]) for r in c.execute('SELECT doc FROM inventory_items ORDER BY rowid')]
    jobs = [r[0] for r in c.execute('SELECT id FROM applied_jobs ORDER BY rowid')]
    if jobs or 'appliedJobs' in result:
        result['appliedJobs'] = jobs
    return result


def get(c, item_id, version=None):
    row = c.execute('SELECT * FROM inventory_items WHERE id=?', (item_id,)).fetchone()
    check(row, 'Item unavailable', 404)
    if version is not None:
        check(row['version'] == version, 'This item changed. Refresh before editing.')
    return row


def sync_questions(c, view, version):
    item = view['item']['id']
    current = set()
    for q in view['questions']:
        q['id'] = digest([item, version, q['key']])
        current.add(q['id'])
        c.execute("""INSERT OR IGNORE INTO clarifications(id,item,version,question,state)
                     VALUES(?,?,?,?,'open')""", (q['id'], item, version, encode(q)))
    for row in c.execute("SELECT id FROM clarifications WHERE item=? AND state='open'", (item,)).fetchall():
        if row[0] not in current:
            c.execute("UPDATE clarifications SET state='superseded' WHERE id=?", (row[0],))


def snapshot(c, day, detail=None):
    result = []
    rows = [get(c, detail)] if detail else c.execute('SELECT * FROM inventory_items ORDER BY rowid DESC')
    for row in rows:
        view = rules.evaluate(json.loads(row['doc']), day)
        sync_questions(c, view, row['version'])
        view['version'] = row['version']
        view['canUndo'] = row['version'] == 1 and bool(c.execute(
            "SELECT 1 FROM inventory_events WHERE item=? AND version=1 AND action='Added'", (row['id'],)).fetchone())
        if not detail:
            view['item'].pop('history', None)
        result.append(view)
    return result


def save(c, item, version, action, op, day):
    if not version:
        check(not c.execute('SELECT 1 FROM inventory_items WHERE id=?', (item['id'],)).fetchone(),
              'Duplicate item ID')
    view = rules.evaluate(item, day)
    doc = view['item']
    values = (version + 1, int(not view['active']), encode(doc), item['id'])
    if version:
        changed = c.execute('UPDATE inventory_items SET version=?,archived=?,doc=? WHERE id=? AND version=?',
                            (*values, version))
        check(changed.rowcount, 'Item version changed')
    else:
        c.execute('INSERT INTO inventory_items(version,archived,doc,id) VALUES(?,?,?,?)', values)
    event = doc['history'][-1]
    c.execute('INSERT INTO inventory_events(item,version,action,operation,day,changes) VALUES(?,?,?,?,?,?)',
              (item['id'], version + 1, action, op, day, encode(event)))
    sync_questions(c, view, version + 1)
    return dict(id=item['id'], version=version + 1)


def change(c, item_id, body, question=None):
    row = get(c, item_id, body.version)
    raw = json.loads(row['doc'])
    day = today()
    if question:
        key = json.loads(question['question'])['key']
        check(key in [q['key'] for q in rules.evaluate(raw, day)['questions']], 'Question changed')
        action = 'Skipped' if body.skip else 'Corrected'
        changes = {key: body.answer}
        if key == 'frozenDate' and body.answer == 'never':
            check(raw.get('storage') != 'freezer', 'Correct storage first')
            changes = {'wasFrozen': 'no'}
        check(body.skip or body.answer not in (None, ''), 'Answer required', 422)
        c.execute("UPDATE clarifications SET state='answered',answer=? WHERE id=?",
                  (encode(dict(skip=body.skip, answer=body.answer)), question['id']))
    else:
        action, changes = body.action, body.changes
        check(action != 'Skipped', 'Use the question endpoint', 422)
    if action == 'Undo intake':
        created = c.execute("SELECT 1 FROM inventory_events WHERE item=? AND version=1 AND action='Added'",
                            (item_id,)).fetchone()
        check(created and body.version == 1, 'Intake has newer changes. Review this item instead.')
    updated = rules.transition(raw, action, day, changes)
    return save(c, updated, body.version, action, body.operation, day)


def matches(a, b):
    def words(obj):
        return re.findall(r'\w+', str(obj.get('name', '')).casefold())
    left, right = words(a), words(b)
    return bool((set(left) & set(right)) - {'organic', 'fresh', 'the'}) or ''.join(left) == ''.join(right)


def context(c):
    keys = ('id', 'name', 'brand', 'packageSize', 'storage')
    return [{k: x[k] for k in keys if k in x}
            for x in (json.loads(r[0]) for r in c.execute('SELECT doc FROM inventory_items WHERE archived=0'))]


def confident(result, item, seen):
    if (result.get('manualFallback') or result.get('warnings') or result.get('possiblyMissing')
            or result.get('mode') == 'Fridge scan' or item.get('confidence') != 'high'
            or item.get('existingId') or item.get('checkMatch') or not item.get('name')
            or item['name'].casefold() in ('unknown', 'food', 'item', 'unidentified')
            or str(item.get('quantity', 1)) not in ('1', '1.0')
            or any(matches(item, other) for other in seen)):
        return False
    if len(result.get('observations', [])) > 1 and len(result['items']) > 1:
        return False
    for evidence in result.get('dateEvidence', []):
        if sum(evidence['id'] in p.get('dateEvidenceIds', []) for p in result['items']) != 1:
            return False
    return True


def decide(c, job, result, index, outcome, op, day, body=None):
    proposal = result['items'][index]
    item_id = None
    if outcome != 'skip':
        fresh = outcome == 'new'
        if fresh:
            item_id = job['id'] + '-' + str(index)
            version = 0
            x = {k: v for k, v in proposal.items() if k in rules.FIELDS and k not in rules.DATES + rules.PRINTED}
            x.update(id=item_id, addedDate=day, intakeJob=job['id'], opened='unknown', storage='unknown',
                     printedDates={}, conflicts=proposal.get('conflicts', {}), history=[],
                     dateInfo={'addedDate': dict(source='server', confidence='confirmed')})
            x['quantity'] = str(x.get('quantity') or 1)
            if result.get('mode') == 'Homemade meal':
                x['category'] = 'leftovers'
            if rules.valid(result.get('trackingStart')):
                x['trackingStart'] = result['trackingStart']
                x['dateInfo']['trackingStart'] = dict(source='capture', confidence='confirmed')
        else:
            check(body and body.itemId and body.version, 'Choose a current item', 422)
            item_id, version = body.itemId, body.version
            row = get(c, item_id, version)
            check(not c.execute('SELECT 1 FROM decisions WHERE job=? AND item=?',
                                (job['id'], item_id)).fetchone(), 'Package already updated in this job')
            check(not row['archived'], 'Item is archived')
            x = rules.normalize(json.loads(row['doc']))
            for key, values in proposal.get('conflicts', {}).items():
                x.setdefault('conflicts', {}).setdefault(key, values)
            for key in ('brand', 'packageSize', 'storageInstructions', 'openedShelfLifeMin', 'openedShelfLifeMax'):
                if not x.get(key) and proposal.get(key):
                    x[key] = proposal[key]
        labels = dict(proposal.get('printedDates', {}))
        if not proposal.get('existingId') and proposal.get('dateType') in rules.PRINTED:
            labels.setdefault(proposal['dateType'], proposal.get('date'))
        for key, value in labels.items():
            if key not in rules.PRINTED or not rules.valid(value):
                continue
            old = x['printedDates'].get(key)
            if old and old != value:
                x.setdefault('conflicts', {})[key] = [old, value]
            elif not old:
                x['printedDates'][key] = value
                x['dateInfo'][key] = dict(source='label readings', confidence='agreement')
        if not x.get('date'):
            kind = next((k for k in rules.PRINTED[:5] if x['printedDates'].get(k)), None)
            if kind:
                x.update(dateType=kind, date=x['printedDates'][kind])
        action = 'Added' if fresh else 'Reviewed'
        x['history'].append(dict(action=action, day=day, job=job['id'], proposal=index,
                                 originalName=proposal.get('originalName'),
                                 source='user' if body else 'automatic'))
        if body and body.changes:
            x = rules.transition(x, 'Corrected', day, body.changes)
        check(str(x.get('name') or '').strip(), 'Product name required', 422)
        save(c, x, version, action, op, day)
    c.execute('INSERT INTO decisions VALUES(?,?,?,?,?)', (job['id'], index, job['attempts'], outcome, item_id))
    c.execute("""UPDATE clarifications SET state='answered',answer=?
                 WHERE job=? AND proposal=? AND state='open'""", (outcome, job['id'], index))
    return item_id


def finish_decisions(c, job, result):
    rows = c.execute('SELECT item FROM decisions WHERE job=?', (job['id'],)).fetchall()
    done = len(rows) == len(result['items']) and bool(rows)
    if done:
        c.execute('INSERT INTO applied_jobs VALUES(?,?,?,?)',
                  (job['id'], job['attempts'], 'server', encode([r[0] for r in rows if r[0]])))
    c.execute('UPDATE jobs SET status=?,stage=? WHERE id=?',
              ('done' if done else 'review', 'Complete' if done else 'Check packages', job['id']))
    return done


def applied(c, job_id):
    return c.execute('SELECT 1 FROM applied_jobs WHERE id=?', (job_id,)).fetchone() is not None


def review(c, job, result, automatic=False):
    if applied(c, job['id']):
        return
    seen = context(c)
    day = today()
    for i, item in enumerate(result.get('items', [])):
        if automatic and confident(result, item, seen):
            decide(c, job, result, i, 'new', job['id'], day)
        else:
            qid = digest([job['id'], job['attempts'], i])
            q = dict(id=qid, key='package', text='New package or already in inventory?', name=item.get('name'))
            c.execute("""INSERT OR IGNORE INTO clarifications(id,job,proposal,version,question,state)
                         VALUES(?,?,?,?,?,'open')""", (qid, job['id'], i, job['attempts'], encode(q)))
        seen.append(item)


def complete(c, job_id, attempt, result):
    c.execute('BEGIN IMMEDIATE')
    job = c.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not job or job['status'] != 'processing' or job['attempts'] != attempt:
        return
    c.execute("UPDATE jobs SET result=?,status='review',error=NULL WHERE id=?", (encode(result), job_id))
    if state(c)['mode'] == 'server' and not applied(c, job_id):
        eligible = c.execute('SELECT eligible FROM submissions WHERE job=?', (job_id,)).fetchone()
        review(c, job, result, bool(eligible and eligible[0]))
        finish_decisions(c, job, result)
        bump(c)


def resolve(c, job_id, body):
    job = c.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    check(job and job['status'] == 'review' and (job['attempts'] or 0) == body.attempt
          and not applied(c, job_id), 'Job changed or already applied')
    result = json.loads(job['result'])
    check(0 <= body.proposal < len(result['items']), 'Unknown proposal', 422)
    check(not c.execute('SELECT 1 FROM decisions WHERE job=? AND proposal=?', (job_id, body.proposal)).fetchone(),
          'Proposal already resolved')
    if body.outcome == 'new':
        check(body.revision == state(c)['revision'], 'Inventory changed. Review possible matches again.')
    item_id = decide(c, job, result, body.proposal, body.outcome, body.operation, today(), body)
    return dict(id=item_id, done=finish_decisions(c, job, result))
