"""Offline verification or online SQLite copy to a NEW file. Uses only stdlib."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)


def verify(path):
    # Only call on a completed, quiescent snapshot.
    with closing(readonly(path)) as db:
        if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('SQLite integrity check failed')
        if db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('Broken foreign key')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'jobs' not in tables:
            raise ValueError('Missing FridgeKeeper jobs table')
        counts = {table: db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                  for table in ('jobs', 'inventory_items', 'applied_jobs', 'inventory_events',
                                'clarifications', 'decisions', 'operations', 'reminder_sent') if table in tables}
        state = ('legacy', 0)
        if 'inventory_state' in tables:
            state = db.execute('SELECT mode,revision FROM inventory_state').fetchone()
            if not state or state[0] == 'staged':
                raise ValueError('Finish or cancel staging before using a standalone backup')
    sha = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            sha.update(chunk)
    return dict(mode=state[0], revision=state[1], rows=counts, sha256=sha.hexdigest())


def snapshot(source, destination):
    if any(Path(str(destination) + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
        raise FileExistsError('Destination has SQLite sidecars. Use a clean directory.')
    with closing(readonly(source)) as src:
        # Never replace a live DB, an earlier snapshot, or a partial copy.
        with destination.open('xb') as f:
            os.fchmod(f.fileno(), 0o600)
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst, pages=256, sleep=0.1)
            if dst.execute('PRAGMA journal_mode=DELETE').fetchone()[0] != 'delete':
                raise ValueError('Could not finalize a standalone SQLite file')
    return verify(destination)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path, nargs='?', help='Omit only for offline verification')
    args = parser.parse_args()
    result = snapshot(args.source, args.destination) if args.destination else verify(args.source)
    print(json.dumps(result, sort_keys=True))
