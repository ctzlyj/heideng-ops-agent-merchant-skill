"""Persist exact binding intents and replies without serializing unrelated shop state per chunk."""
from contextlib import closing
import json
import sqlite3
import time
from uuid import UUID, uuid4

from pop_safety import fingerprint


CHUNK_SIZE = 50


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _database(path, marker):
    identifier = marker['id']
    if marker.get('status') != 'intent' or str(UUID(identifier)) != identifier:
        raise ValueError('Invalid binding checkpoint reference; preserve the original receipts')
    return path.parent / ('binding-' + identifier + '.sqlite3')


def materialize(path, state, *, _recover_hot=True):
    """Read one consistent checkpoint; a read-only report never deletes it or writes task.json."""
    marker = state.get('bindingCheckpoint')
    if marker is None:
        return state
    db = _database(path, marker)
    if not db.is_file():
        # A concurrent successful compaction may just have replaced the referring snapshot.
        current = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(current.get('jobs'), dict) and current.get('bindingCheckpoint') is None:
            return current
        raise ValueError('Missing binding checkpoint; preserve the original receipts')
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
            conn.execute('BEGIN')
            if conn.execute('SELECT id FROM run').fetchall() != [(marker['id'],)]:
                raise ValueError('Binding checkpoint belongs to another run')
            for rid, raw, status, reason, updated in conn.execute(
                    'SELECT id, request, status, reason, updated FROM bindings ORDER BY id'):
                request = json.loads(raw)
                spu, kind = request['spuId'], str(request['materialType'])
                digest = fingerprint(request['body'])
                bindings = state['jobs'][spu].setdefault('material_bindings', {})
                if digest != request['fingerprint'] or bindings.get(kind, {}).get('fingerprint') not in (None, digest):
                    raise ValueError('Binding checkpoint fingerprint disagrees with the original task')
                chunks = []
                for position, body, reply in conn.execute(
                        'SELECT position, body, reply FROM chunks WHERE binding=? ORDER BY position', (rid,)):
                    if position != len(chunks):
                        raise ValueError('Binding chunk sequence is incomplete')
                    chunk_body = json.loads(body)
                    parent = request['body']
                    start = position * CHUNK_SIZE
                    rows = parent['skuMaterials'][start:start+CHUNK_SIZE]
                    if not rows or chunk_body != {**parent, 'skuMaterials': rows}:
                        raise ValueError('Binding chunk differs from the original authorized SKU range')
                    chunk = {'body': chunk_body, 'status': 'intent'}
                    if reply is not None:
                        chunk.update(status='accepted', receipt=json.loads(reply))
                    chunks.append(chunk)
                if not chunks:
                    raise ValueError('Binding checkpoint is missing its first dispatch')
                if status == 'submitted' and (len(chunks) != (len(request['body']['skuMaterials']) + CHUNK_SIZE - 1) // CHUNK_SIZE
                                              or any(chunk['status'] != 'accepted' for chunk in chunks)):
                    raise ValueError('Submitted binding checkpoint has incomplete receipts')
                record = {'request': request, 'fingerprint': digest, 'status': status,
                          'chunks': chunks, 'updatedAt': updated}
                if reason:
                    record['reason'] = reason
                bindings[kind] = record
    except (sqlite3.Error, KeyError, TypeError, json.JSONDecodeError) as error:
        if _recover_hot and getattr(error, 'sqlite_errorname', '') == 'SQLITE_READONLY_ROLLBACK':
            # Only SQLite may unwind its uncommitted transaction after a killed writer.
            # mode=rw opens an existing local journal without creating or resetting it.
            with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=rw', uri=True)) as conn:
                conn.execute('SELECT id FROM run').fetchall()
            return materialize(path, state, _recover_hot=False)
        raise ValueError('Unreadable binding checkpoint; preserve the original receipts') from error
    state.pop('bindingCheckpoint')
    return state


def submit(agent, client, requests, path, state, on_submitted=None):
    errors = {}
    submitted = 0
    browser_required = False
    if not requests:
        return submitted, browser_required, errors
    marker = {'id': str(uuid4()), 'status': 'intent'}
    db = _database(path, marker)
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript('''
            CREATE TABLE run(id TEXT NOT NULL);
            CREATE TABLE bindings(id INTEGER PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL,
                                  reason TEXT, updated INTEGER NOT NULL);
            CREATE TABLE chunks(binding INTEGER NOT NULL, position INTEGER NOT NULL, body TEXT NOT NULL,
                                reply TEXT, PRIMARY KEY(binding, position));
        ''')
        with conn:
            conn.execute('INSERT INTO run VALUES (?)', (marker['id'],))
        state['bindingCheckpoint'] = marker
        agent._save_state(path, state)
        for request in requests:
            spu, kind = request['spuId'], int(request['materialType'])
            bindings = state['jobs'][spu].setdefault('material_bindings', {})
            digest = fingerprint(request['body'])
            previous = bindings.get(str(kind)) or {}
            if digest != request['fingerprint'] or previous.get('fingerprint') not in (None, digest):
                raise agent.JdoWriteUncertainError('binding request changed after planning')
            if previous.get('status') not in (None, 'planned'):
                raise agent.JdoWriteUncertainError('stale binding plan; reconcile receipts before execution')
            record = {'request': request, 'fingerprint': digest, 'status': 'intent',
                      'chunks': [], 'updatedAt': int(time.time())}
            bindings[str(kind)] = record
            rid = None
            try:
                for position, group in enumerate(agent._chunks(request['body']['skuMaterials'], CHUNK_SIZE)):
                    body = {**request['body'], 'skuMaterials': list(group)}
                    # Save the header and first intent together. A crash before commit cannot issue a call.
                    with conn:
                        if rid is None:
                            rid = conn.execute('INSERT INTO bindings(request,status,updated) VALUES (?,?,?)',
                                               (_encode(request), 'intent', record['updatedAt'])).lastrowid
                        conn.execute('INSERT INTO chunks(binding,position,body) VALUES (?,?,?)',
                                     (rid, position, _encode(body)))
                    chunk = {'body': body, 'status': 'intent'}
                    record['chunks'].append(chunk)
                    reply = client.bind_sku_materials(body)
                    with conn:
                        conn.execute('UPDATE chunks SET reply=? WHERE binding=? AND position=?',
                                     (_encode(reply), rid, position))
                    chunk.update(status='accepted', receipt=reply)
                record.update(status='submitted', reason='submitted')
                submitted += 1
                if on_submitted is not None:
                    on_submitted(request, submitted)
            except agent.JdoPermissionError:
                record.update(status='rejected', reason='official permission denied')
                browser_required = True
                errors.update({(r['spuId'], int(r['materialType'])): 'official permission denied' for r in requests})
                break
            except (agent.JdoUnavailableError, agent.JdoWriteUncertainError):
                record.update(status='unknown', reason='transport result unknown')
                raise agent.JdoWriteUncertainError('binding result unknown; stop and reconcile exact request') from None
            except agent.JdoError:
                errors[spu, kind] = 'official request rejected'
                record.update(status='rejected', reason=errors[spu, kind])
            except Exception:
                record.update(status='unknown', reason='transport result unknown')
                raise agent.JdoWriteUncertainError('binding result unknown; stop and reconcile exact request') from None
            finally:
                if rid is not None:
                    with conn:
                        conn.execute('UPDATE bindings SET status=?, reason=? WHERE id=?',
                                     (record['status'], record.get('reason'), rid))
    # Publish all in-memory receipts before retiring the journal. An interruption leaves the
    # original task snapshot and a readable journal, including the last pre-network intent.
    state.pop('bindingCheckpoint')
    agent._save_state(path, state)
    try:
        db.unlink()
    except OSError:
        pass  # A read-only observer may still hold it on Windows. The compacted snapshot is complete.
    return submitted, browser_required, errors
