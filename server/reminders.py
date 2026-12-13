"""Schedule from the current inventory, with pre-cutover projection compatibility."""
from datetime import date, datetime, time
import logging
import os
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
import requests
import inventory


class Reminder(BaseModel):
    key: str = Field(pattern=r'^[0-9a-f]{64}$')
    due: date
    urgent: date | None = None
    group: Literal['check', 'review', 'thaw']


class Schedule(BaseModel):
    rows: list[Reminder]


def initialize(c):
    c.execute("""CREATE TABLE IF NOT EXISTS reminder_schedule(
        token TEXT PRIMARY KEY, due TEXT, urgent TEXT, category TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS reminder_sent(
        event TEXT PRIMARY KEY, sent TEXT)""")


def replace(c, schedule):
    c.execute('DELETE FROM reminder_schedule')
    c.executemany('INSERT INTO reminder_schedule VALUES(?,?,?,?)', [
        (r.key, r.due.isoformat(), r.urgent.isoformat() if r.urgent else None, r.group)
        for r in schedule.rows])


def publish(message):
    headers = {'Content-Type': 'text/plain; charset=utf-8'}
    token = os.getenv('NTFY_TOKEN')
    if token:
        headers['Authorization'] = 'Bearer ' + token
    response = requests.post(os.environ['NTFY_URL'], data=message.encode(),
                             headers=headers, timeout=8, allow_redirects=False)
    if not 200 <= response.status_code < 300:
        raise RuntimeError('Notification rejected')


def due_items(c, day):
    rows = []
    for view in inventory.snapshot(c, day):
        x = view['item']
        if not x['reminderDate'] or x['reminderDate'] > day:
            continue
        urgent = [r for r in view['reminders'] if r['kind'] == 'safety' and r['date'] <= day]
        group = {'Needs clarification': 'check', 'Consider thawing': 'thaw'}.get(view['group'], 'review')
        rows.append(dict(category=group, token=inventory.digest([x['id'], urgent]),
                         urgent=max((r['date'] for r in urgent), default=None)))
    return rows


def tick(db, now, send, at, immediate):
    # Wall-clock comparison handles a skipped hour. The local date key covers
    # both occurrences of a repeated hour and survives process restarts.
    day = now.date().isoformat()
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        state = inventory.state(c)
        if state['mode'] == 'staged':
            return
        if state['mode'] == 'server':
            due = due_items(c, day)
        else:
            due = c.execute('SELECT * FROM reminder_schedule WHERE due<=?', (day,)).fetchall()
        pending = c.execute("""SELECT COUNT(*) FROM jobs WHERE status IN ('review','failed')
                               AND id NOT IN (SELECT id FROM applied_jobs)""").fetchone()[0]
        daily = 'daily/' + day
        digest = now.time() >= at and not c.execute(
            'SELECT 1 FROM reminder_sent WHERE event=?', (daily,)).fetchone()
        urgent = ['urgent/' + row['token'] + '/' + row['urgent'] for row in due
                  if row['urgent'] and row['urgent'] <= day]
        events = [event for event in urgent if not c.execute(
            'SELECT 1 FROM reminder_sent WHERE event=?', (event,)).fetchone()]
        if digest and (due or pending):
            counts = [sum(r['category'] == group for r in due) for group in ('review','check','thaw')]
            message = (f'FridgeKeeper: {counts[0]} to review, {counts[1]} to clarify, '
                       f'{counts[2]} freezer checks, {pending} in Inbox. '
                       f'{len(urgent)} handling checks due. Open Today.')
            events.append(daily)
        elif immediate and events:
            message = f'FridgeKeeper: {len(events)} new handling checks. Open Today.'
        else:
            return
        # Reserve before external I/O. Never repeat an uncertain dispatch on restart.
        c.executemany('INSERT INTO reminder_sent VALUES(?,?)', [(e, day) for e in events])
    with db() as c:
        current = inventory.state(c)
        if current['revision'] != state['revision'] or current['mode'] != state['mode']:
            c.executemany('DELETE FROM reminder_sent WHERE event=?', [(e,) for e in events])
            return
    try:
        send(message)
    except Exception as exc:
        if isinstance(exc, (requests.ReadTimeout, requests.ConnectionError)) and not isinstance(exc, requests.ConnectTimeout):
            raise  # Delivery may have succeeded before the connection was lost.
        with db() as c:
            c.executemany('DELETE FROM reminder_sent WHERE event=?', [(e,) for e in events])
        raise


def run(db, stop):
    while not stop.is_set():
        try:
            now = datetime.now(ZoneInfo(os.getenv('DIGEST_ZONE', 'America/Detroit')))
            tick(db, now, publish, time.fromisoformat(os.getenv('DIGEST_TIME', '09:00')),
                 os.getenv('IMMEDIATE_REMINDERS') == '1')
        except Exception as exc:
            logging.getLogger('uvicorn.error').warning('Reminder tick failed: %s', type(exc).__name__)
        stop.wait(45)
