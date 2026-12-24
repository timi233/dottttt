"""Exact current memory read, one-shot creation, and actual local HTTP loss.

Memory is hard-deletable. A request nonce can never be replayed in its service
lifetime; a restarted service accepts only its new epoch and derives a new row
ID. These fixtures contain only disposable synthetic text.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, RemoteDisconnected
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from assistant_store import memory_create_id, memory_match
from server import Handler
from test_proposal_http import request
from test_task_alerts import running_httpd

ROOT = '/api/assistant'
ONCE = ROOT + '/memory/once'
MEMORY = ROOT + '/memory'
TEXT = '合成记忆：偏好红茶'


class ManualMemoryOnce(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / 'synthetic.sqlite'

    def call(self, app, path, body=None, status=200):
        actual, doc = request(app.server_port, path, body)
        self.assertEqual(actual, status, doc)
        return doc

    def payload(self, app, rid=None):
        return {'text': TEXT, 'creation_epoch': self.call(app, ROOT)['memory_create_epoch'],
                'request_id': rid or uuid4().hex}

    def ident(self, body):
        return memory_create_id(body['creation_epoch'], body['request_id'])

    def test_actual_response_loss_current_read_edit_delete_old_epoch_and_new_identity(self):
        with running_httpd(self.db) as app:
            body = self.payload(app)
            key = self.ident(body)
            drop = []
            real = Handler.reply
            def lose(handler, status, row, *args, **kwargs):
                if handler.server is app and handler.command == 'POST' and handler.path == ONCE and status == 200:
                    drop.append(row)
                    handler.close_connection = True
                else:
                    return real(handler, status, row, *args, **kwargs)
            with patch.object(Handler, 'reply', new=lose):
                with self.assertRaises(RemoteDisconnected):
                    request(app.server_port, ONCE, body)
            [saved] = drop
            self.assertEqual(saved['id'], key)
            self.assertEqual(self.call(app, MEMORY+'/'+key), saved)
            self.call(app, ONCE, body, status=400)  # even same text is NOT a replay
            self.assertEqual(self.call(app, ROOT)['memory'], [saved])
            edited = self.call(app, MEMORY, {'id': key, 'text': TEXT+' changed', 'if_match': memory_match(key, TEXT)})
            self.assertEqual((edited['id'], edited['created_at']), (key, saved['created_at']))
            self.assertEqual(self.call(app, MEMORY+'/'+key), edited)  # actual CURRENT row, no history claim
            self.call(app, ONCE, body, status=400)
            self.call(app, MEMORY, {'id': key, 'delete': True, 'if_match': memory_match(key, edited['text'])})
            self.call(app, MEMORY+'/'+key, status=400)
            self.call(app, ONCE, body, status=400)
            self.assertEqual(self.call(app, ROOT)['memory'], [])
        with running_httpd(self.db) as restarted:
            self.assertNotEqual(self.call(restarted, ROOT)['memory_create_epoch'],body['creation_epoch'])
            self.call(restarted, ONCE, body, status=400)
            self.call(restarted, MEMORY+'/'+key, status=400)
            fresh = self.payload(restarted, body['request_id'])
            new = self.call(restarted, ONCE, fresh)
            self.assertEqual(new['id'], self.ident(fresh))
            self.assertNotEqual(new['id'], key)
            # An old edit/delete precondition can never apply to this new row.
            self.call(restarted, MEMORY, {'id': key, 'delete': True, 'if_match': memory_match(key,TEXT)}, status=400)
            self.assertEqual(self.call(restarted, MEMORY+'/'+new['id']), new)

    def test_two_concurrent_attempts_one_row_and_deliberate_repeated_text_still_independent(self):
        with running_httpd(self.db) as app:
            body = self.payload(app)
            gate = Barrier(2)
            def submit():
                gate.wait(timeout=5)
                return request(app.server_port, ONCE, body)
            with ThreadPoolExecutor(2) as workers:
                results = [workers.submit(submit) for _ in range(2)]
                replies = [f.result(timeout=8) for f in results]
            self.assertEqual(sorted(code for code,_ in replies), [200,400])
            created, = [doc for code,doc in replies if code==200]
            self.assertEqual(created['id'], self.ident(body))
            second = self.call(app, ONCE, self.payload(app))
            legacy1 = self.call(app, MEMORY, {'text':TEXT})
            legacy2 = self.call(app, MEMORY, {'text':TEXT})
            rows = self.call(app, ROOT)['memory']
            self.assertEqual([r['id'] for r in rows], [legacy2['id'],legacy1['id'],second['id'],created['id']])
            self.assertEqual([r['text'] for r in rows], [TEXT]*4)
            self.assertEqual(len({r['id'] for r in rows}), 4)

    def test_bounded_consumption_even_failure_or_delete_never_evicts(self):
        with patch('assistant_api.MEMORY_CREATE_CAP', 2), running_httpd(self.db) as app:
            first = self.payload(app)
            second = self.payload(app)
            # A failed storage admission still consumes its valid nonce.
            with patch.object(app.assistant.store, '_insert_manual_memory_once', side_effect=ValueError('synthetic storage refusal')):
                self.call(app, ONCE, first, status=400)
            self.call(app, ONCE, first, status=400)
            self.call(app, MEMORY+'/'+self.ident(first), status=400)
            row = self.call(app, ONCE, second)
            self.call(app, MEMORY, {'id': row['id'], 'delete': True, 'if_match': memory_match(row['id'],TEXT)})
            self.call(app, ONCE, second, status=400)
            self.call(app, ONCE, self.payload(app), status=400)
            self.assertEqual(self.call(app, ROOT)['memory'], [])
            self.assertEqual(len(app.assistant._used_memory_creates), 2)
            # The trusted legacy independent creation contract is untouched.
            self.assertEqual(self.call(app, MEMORY, {'text':TEXT})['text'],TEXT)

    def test_origin_metadata_duplicate_fields_and_wrong_shapes_refused(self):
        with running_httpd(self.db) as app:
            body = self.payload(app)
            key = self.ident(body)
            origin = 'http://127.0.0.1:'+str(app.server_port)
            raw = json.dumps(body).encode()
            def wire(method,path,data=None,site=(),include_origin=True):
                with closing(HTTPConnection('127.0.0.1', app.server_port, timeout=5)) as conn:
                    conn.putrequest(method,path)
                    for value in site:
                        conn.putheader('Sec-Fetch-Site',value)
                    if include_origin:
                        conn.putheader('Origin',origin)
                    if data is not None:
                        conn.putheader('Content-Type','application/json')
                        conn.putheader('Content-Length',str(len(data)))
                    conn.endheaders(data)
                    response=conn.getresponse()
                    response.read()
                    return response.status
            for site in (('same-site',),('none',),('cross-site',),('same-origin','same-origin')):
                self.assertEqual(wire('POST',ONCE,raw,site=site),403)
                self.assertEqual(wire('GET',MEMORY+'/'+key,site=site),403)
            self.assertEqual(wire('POST',ONCE,raw,site=('same-origin',),include_origin=False),403)
            self.assertEqual(wire('POST',ONCE,raw[:-1]+b',"text":"wrong"}'),400)
            self.call(app,ONCE,{**body,'id':key},status=400)
            self.call(app,ONCE,{**body,'request_id':'A'*32},status=400)
            self.call(app,ONCE,{**body,'creation_epoch':None},status=400)
            self.call(app,MEMORY+'/'+key,status=400)
            self.assertEqual(self.call(app,ROOT)['memory'],[])
            self.assertEqual(wire('POST',ONCE,raw,site=('same-origin',)),200)
            self.assertEqual(wire('GET',MEMORY+'/'+key,site=('same-origin',)),200)
