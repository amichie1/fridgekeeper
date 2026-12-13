"""Explicit inventory handoff. The original vault is never modified."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException

import inventory as inv
import lifecycle


def object_pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('Duplicate JSON field')
    return obj


def parse(encoded):
    try:
        raw = base64.b64decode(encoded, validate=True)
        inventory = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=object_pairs)
        inv.encode(inventory)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise HTTPException(422, 'Invalid UTF-8 inventory or duplicate JSON fields') from exc
    inv.check(isinstance(inventory, dict) and isinstance(inventory.get('items'), list)
              and isinstance(inventory.get('appliedJobs', []), list), 'Invalid inventory format', 422)
    for ids in ([x.get('id') if isinstance(x, dict) else None for x in inventory['items']],
                inventory.get('appliedJobs', [])):
        inv.check(all(isinstance(i, str) and i.strip() and '/' not in i and i not in ('.', '..')
                      and i.isprintable() for i in ids) and len(ids) == len(set(ids)),
                  'Missing, unsupported or duplicate ID. Resolve before importing.', 422)
    for item in inventory['items']:
        for key, kind in [('history', list), ('skipped', list), ('printedDates', dict),
                          ('dateInfo', dict), ('conflicts', dict), ('category', str)]:
            inv.check(key not in item or isinstance(item[key], kind), f'Invalid {key} for {item["id"]}', 422)
        inv.check(all(isinstance(k, str) for k in item.get('skipped', [])), 'Invalid skipped fields', 422)
        inv.check(all(isinstance(values, list) and all(lifecycle.valid(v) for v in values)
                      for values in item.get('conflicts', {}).values()), 'Invalid date choices', 422)
        lifecycle.evaluate(item, inv.today())
    return raw, inventory


def jobs_hash(c):
    h = hashlib.sha256()
    for row in c.execute('SELECT * FROM jobs ORDER BY rowid'):
        h.update(inv.encode(list(row)).encode())
    return h.hexdigest()


def backup_dir(c):
    path = Path(c.execute('PRAGMA database_list').fetchone()[2]).parent / 'backups'
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def backup(c, raw):
    prefix = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex
    path = backup_dir(c) / (prefix + '.json')
    with path.open('xb') as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    inv.check(path.read_bytes() == raw, 'Vault backup verification failed', 500)
    return path.name


def backup_db(c, fingerprint):
    # The caller holds a reserved writer lock. Copy from a separate reader.
    db = c.execute('PRAGMA database_list').fetchone()[2]
    path = backup_dir(c) / (uuid.uuid4().hex + '.sqlite')
    with path.open('xb') as f:
        os.fchmod(f.fileno(), 0o600)
    source = sqlite3.connect(db)
    target = sqlite3.connect(path)
    try:
        source.backup(target)
        inv.check(target.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
                  and jobs_hash(target) == fingerprint, 'SQLite backup verification failed', 500)
    finally:
        source.close()
        target.close()
    return path.name


def receipt(c, key):
    row = c.execute('SELECT * FROM imports WHERE id=?', (key,)).fetchone()
    inv.check(row, 'Unknown import', 404)
    return {**json.loads(row['receipt']), 'status': row['status']}


def preview(c, encoded):
    raw, data = parse(encoded)
    c.execute('BEGIN IMMEDIATE')
    state = inv.state(c)
    checksum = inv.digest(raw)
    if state['import_id']:
        existing = receipt(c, state['import_id'])
        inv.check(existing['digest'] == checksum, 'A different inventory is staged or active')
        return existing
    inv.require(c, 'vault')
    inv.check(not c.execute('SELECT 1 FROM inventory_items').fetchone(), 'Inventory already populated')
    jobs = jobs_hash(c)
    key = inv.digest([state['inventory_id'], state['schema_version'], state['revision'], checksum, jobs])
    if c.execute('SELECT 1 FROM imports WHERE id=?', (key,)).fetchone():
        previous = receipt(c, key)
        saved = backup_dir(c) / previous['backup']
        if not saved.is_file() or saved.read_bytes() != raw:
            previous['backup'] = backup(c, raw)
            c.execute('UPDATE imports SET receipt=? WHERE id=?', (inv.encode(previous), key))
        return previous
    applied = set(data.get('appliedJobs', []))
    blocked, reviews = [], []
    for job in c.execute('SELECT id,status,claim FROM jobs'):
        if job['status'] == 'processing' or (job['claim'] and job['id'] not in applied):
            blocked.append(job['id'])
        if job['status'] in ('review', 'queued', 'failed') and job['id'] not in applied:
            reviews.append(job['id'])
    names, similar, uncertain = {}, [], []
    for x in data['items']:
        name = str(x.get('name', '')).strip().casefold()
        if name and name in names:
            similar.append([names[name], x['id']])
        names[name] = x['id']
        if any(v and not lifecycle.valid(v) for v in
               [x.get('date'), *(x.get(k) for k in lifecycle.DATES), *x.get('printedDates', {}).values()]):
            uncertain.append(x['id'])
    result = dict(id=key, inventoryId=state['inventory_id'], digest=checksum, revision=state['revision'],
                  items=len(data['items']), appliedJobs=len(applied), blocked=blocked, historical=reviews,
                  similar=similar, uncertainDates=uncertain, backup=backup(c, raw))
    c.execute("INSERT INTO imports VALUES(?,?,?,?,'preview')", (key, checksum, jobs, inv.encode(result)))
    return receipt(c, key)


def verify(c, info, raw, data):
    source = backup_dir(c) / info['backup']
    inv.check(source.is_file() and source.read_bytes() == raw, 'Vault backup missing or changed')
    inv.check(inv.encode(inv.export(c)) == inv.encode(data), 'Staged inventory differs from source')
    inv.check(inv.digest(raw) == info['digest'], 'Vault changed since preview')


def advance(c, key, encoded, activate=False):
    raw, data = parse(encoded)
    c.execute('BEGIN IMMEDIATE')
    info = receipt(c, key)
    state = inv.state(c)
    inv.check(info['digest'] == inv.digest(raw), 'Vault changed. Preview again.')
    if info['status'] == 'active' or (info['status'] == 'staged' and not activate):
        return info
    inv.check(not info['blocked'], 'Wait for processing and reconcile outstanding claims')
    inv.check(state['revision'] == info['revision'] and state['inventory_id'] == info['inventoryId'],
              'Preview is stale')
    jobs = c.execute('SELECT jobs_hash FROM imports WHERE id=?', (key,)).fetchone()[0]
    inv.check(jobs == jobs_hash(c), 'Jobs changed. Preview again.')
    if activate:
        inv.require(c, 'staged')
        inv.check(info['status'] == 'staged' and state['import_id'] == key, 'Stage this import first')
        verify(c, info, raw, data)
        database = backup_dir(c) / info['databaseBackup']
        inv.check(database.is_file() and file_hash(database) == info['databaseDigest'], 'SQLite backup changed')
        c.execute("UPDATE inventory_state SET mode='server',revision=revision+1")
        c.execute("UPDATE imports SET status='active' WHERE id=?", (key,))
        inv.snapshot(c, inv.today())
        for job in c.execute("SELECT * FROM jobs WHERE status='review'"):
            inv.review(c, job, json.loads(job['result'] or '{}'))
        for job in c.execute('SELECT id,payload FROM jobs WHERE payload IS NOT NULL'):
            try:
                images = json.loads(job['payload']).get('images', [])
            except (ValueError, AttributeError):
                continue
            for image in images or []:
                c.execute('INSERT OR IGNORE INTO photo_hashes VALUES(?,?)', (job['id'], inv.digest(image)))
        return receipt(c, key)
    inv.require(c, 'vault')
    inv.check(info['status'] == 'preview', 'Preview again')
    source = backup_dir(c) / info['backup']
    inv.check(source.is_file() and source.read_bytes() == raw, 'Vault backup changed. Preview again.')
    info['databaseBackup'] = backup_db(c, jobs)
    info['databaseDigest'] = file_hash(backup_dir(c) / info['databaseBackup'])
    extra = {k: v for k, v in data.items() if k != 'items'}
    if 'appliedJobs' in extra:
        extra['appliedJobs'] = []
    c.execute("UPDATE inventory_state SET mode='staged',extras=?,import_id=?", (inv.encode(extra), key))
    for x in data['items']:
        c.execute('INSERT INTO inventory_items VALUES(?,1,?,?)',
                  (x['id'], int(x.get('lifecycleStatus') in lifecycle.ARCHIVE), inv.encode(x)))
    c.executemany("INSERT INTO applied_jobs(id,source) VALUES(?,'vault')",
                  [(job,) for job in data.get('appliedJobs', [])])
    verify(c, info, raw, data)
    info['verified'] = True
    c.execute("UPDATE imports SET status='staged',receipt=? WHERE id=?", (inv.encode(info), key))
    return receipt(c, key)


def file_hash(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def cancel(c, key):
    c.execute('BEGIN IMMEDIATE')
    inv.require(c, 'staged')
    inv.check(inv.state(c)['import_id'] == key, 'Different staged import')
    # Only staged copies exist before activation. Retain both backups and all jobs.
    c.execute('DELETE FROM inventory_items')
    c.execute('DELETE FROM applied_jobs')
    c.execute("UPDATE imports SET status='cancelled' WHERE id=?", (key,))
    c.execute("UPDATE inventory_state SET mode='vault',revision=revision+1,extras='{}',import_id=NULL")
    return receipt(c, key)
