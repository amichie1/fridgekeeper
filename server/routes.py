"""Authenticated inventory, review and migration API."""
import json
import os
import secrets
from typing import Literal
from fastapi import Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

import inventory as inv
import migration


class Mutation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    inventoryId: str
    operation: str = Field(min_length=1, max_length=128)


class Action(Mutation):
    version: int = Field(ge=1)
    action: str
    changes: dict = Field(default_factory=dict)


class Answer(Mutation):
    version: int = Field(ge=1)
    skip: bool = False
    answer: str | None = None


class Resolution(Mutation):
    attempt: int
    proposal: int
    outcome: Literal['new', 'match', 'skip']
    itemId: str | None = None
    version: int | None = Field(None, ge=1)
    revision: int | None = None
    changes: dict = Field(default_factory=dict)


class Retry(Mutation):
    attempt: int
    dismiss: bool = False


class Source(BaseModel):
    source: str


class Commit(Source):
    id: str


def import_auth(x_import_token: str = Header(default='')):
    token = os.getenv('IMPORT_TOKEN')
    if not token or token == os.getenv('API_TOKEN') or not secrets.compare_digest(token.encode(), x_import_token.encode()):
        raise HTTPException(403, 'Separate import authorization required')


def register(app, db):
    migration_auth = [Depends(import_auth)]

    @app.get('/capabilities')
    def capabilities():
        with db() as c:
            s = inv.state(c)
            return dict(mode=s['mode'], inventoryId=s['inventory_id'], revision=s['revision'],
                        schema=s['schema_version'], rules=s['rules_version'], api=1, importId=s['import_id'])

    @app.post('/imports/preview', dependencies=migration_auth)
    def preview(body: Source):
        with db() as c:
            return migration.preview(c, body.source)

    @app.post('/imports/commit', dependencies=migration_auth)
    def commit(body: Commit):
        with db() as c:
            return migration.advance(c, body.id, body.source)

    @app.get('/imports/{key}', dependencies=migration_auth)
    def receipt(key: str):
        with db() as c:
            return migration.receipt(c, key)

    @app.post('/imports/{key}/activate', dependencies=migration_auth)
    def activate(key: str, body: Source):
        with db() as c:
            return migration.advance(c, key, body.source, True)

    @app.post('/imports/{key}/cancel', dependencies=migration_auth)
    def cancel(key: str):
        with db() as c:
            return migration.cancel(c, key)

    @app.get('/inventory/export')
    def export():
        with db() as c:
            c.execute('BEGIN')
            inv.require(c)
            return inv.export(c)

    @app.get('/inventory')
    def inventory(response: Response, if_none_match: str = Header(default='')):
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            inv.require(c)
            s, day = inv.state(c), inv.today()
            tag = '"' + inv.digest([s['inventory_id'], s['revision'], day, s['rules_version']]) + '"'
            if if_none_match == tag:
                return Response(status_code=304, headers={'ETag': tag})
            response.headers['ETag'] = tag
            return dict(inventoryId=s['inventory_id'], revision=s['revision'], day=day, items=inv.snapshot(c, day))

    @app.get('/inventory/{item_id}')
    def item(item_id: str):
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            inv.require(c)
            view = inv.snapshot(c, inv.today(), item_id)[0]
            evidence = []
            for row in c.execute("""SELECT jobs.result,decisions.proposal FROM decisions
                                    JOIN jobs ON jobs.id=decisions.job WHERE decisions.item=?""", (item_id,)):
                result = json.loads(row['result'])
                evidence.append(dict(proposal=row['proposal'], observations=result.get('observations'),
                                     dates=[{k:v for k,v in e.items() if k != 'crop'}
                                            for e in result.get('dateEvidence', [])]))
            return {**view, 'evidence': evidence}

    @app.post('/inventory/{item_id}/actions')
    def action(item_id: str, body: Action):
        with db() as c:
            return inv.operation(c, ['action', item_id], body, lambda: inv.change(c, item_id, body))

    @app.get('/clarifications')
    def questions():
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            inv.require(c)
            inv.snapshot(c, inv.today())
            return [{**dict(row), 'question': json.loads(row['question'])}
                    for row in c.execute("SELECT * FROM clarifications WHERE state='open'")]

    @app.post('/clarifications/{qid}/answer')
    def answer(qid: str, body: Answer):
        with db() as c:
            def apply():
                row = c.execute("SELECT * FROM clarifications WHERE id=? AND state='open'", (qid,)).fetchone()
                inv.check(row and row['item'] and row['version'] == body.version, 'Question changed or requires package review')
                return inv.change(c, row['item'], body, row)
            return inv.operation(c, ['answer', qid], body, apply)

    @app.post('/jobs/{job_id}/resolve')
    def resolve(job_id: str, body: Resolution):
        with db() as c:
            return inv.operation(c, ['resolve', job_id], body, lambda: inv.resolve(c, job_id, body))

    @app.post('/jobs/{job_id}/reprocess')
    def reprocess(job_id: str, body: Retry):
        with db() as c:
            def apply():
                inv.check(not inv.applied(c, job_id) and not c.execute(
                    'SELECT 1 FROM decisions WHERE job=?', (job_id,)).fetchone(), 'Already applied in whole or part')
                status = 'done' if body.dismiss else 'queued'
                changed = c.execute("""UPDATE jobs SET status=?,error=NULL,stage=NULL
                    WHERE id=? AND status IN ('failed','review') AND claim IS NULL
                    AND COALESCE(attempts,0)=? AND payload IS NOT NULL""", (status, job_id, body.attempt))
                inv.check(changed.rowcount, 'Job changed or unavailable')
                c.execute("UPDATE clarifications SET state='superseded' WHERE job=? AND state='open'", (job_id,))
                if body.dismiss:
                    c.execute("INSERT INTO applied_jobs VALUES(?,?,'dismissed','[]')", (job_id, body.attempt))
                return dict(status=status)
            return inv.operation(c, ['reprocess', job_id], body, apply)
