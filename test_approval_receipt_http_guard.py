"""Real local HTTP controls for exact approval creation/lookup, synthetic only."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_api import ROOT
from test_task_alerts import running_httpd


class ApprovalReceiptHTTPGuard(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.root = folder / 'fixture.sqlite'
        self.server = self.enterContext(running_httpd(self.root))
        self.port = self.server.server_port
        self.origin = f'http://127.0.0.1:{self.port}'

    def call(self, method, path, body=None, *, site=(), origins=()):
        # Use real wire headers incl duplicated values, not a mocked handler.
        with closing(HTTPConnection('127.0.0.1', self.port, timeout=8)) as conn:
            conn.putrequest(method, ROOT + path)
            for value in site:
                conn.putheader('Sec-Fetch-Site', value)
            for value in origins:
                conn.putheader('Origin', value)
            if body is not None:
                conn.putheader('Content-Type', 'application/json')
                conn.putheader('Content-Length', str(len(body)))
            conn.endheaders(body)
            with closing(conn.getresponse()) as response:
                return response.status, json.loads(response.read())

    def test_receipt_route_refuses_explicit_non_origin_metadata_no_effect(self):
        for area, payload in (
                ('drafts', {'text': 'synthetic draft'}),
                ('actions', {'title': 'synthetic title', 'text': 'synthetic preview'})):
            key = 'b'*32 if area == 'drafts' else 'c'*32
            path = '/' + area
            raw = json.dumps({**payload, 'request_id': key}).encode()
            for site in (('same-site',), ('none',), ('cross-site',),
                         ('same-origin', 'same-origin'), ('same-origin', 'same-site')):
                with self.subTest(area=area, site=site):
                    self.assertEqual(self.call('POST', path, raw, site=site,
                                               origins=(self.origin,))[0], 403)
                    self.assertEqual(self.call('GET', path+'/'+key, site=site)[0], 403)
            self.assertEqual(self.call('POST', path, raw, site=('same-origin',))[0], 403)
            self.assertEqual(self.call('GET', path+'/'+key)[0], 400)
            status, created = self.call('POST', path, raw, site=('same-origin',),
                                        origins=(self.origin,))
            self.assertEqual(status, 200)
            self.assertEqual(created['id'], key)
            self.assertEqual(created['state'], 'pending')
            self.assertEqual(self.call('GET', path+'/'+key, site=('same-origin',)), (200, created))
            self.assertEqual(self.call('GET', path+'/'+key), (200, created))
            self.assertEqual(self.call('POST', path, raw), (200, created))
            for site in (('same-site',), ('none',), ('same-origin', 'same-origin')):
                self.assertEqual(self.call('GET', path+'/'+key, site=site)[0], 403)
        self.assertFalse((self.root.parent / (self.root.name + '.artifacts')).exists())

    def test_duplicate_keys_never_dispatch_legacy_or_tracked_creation(self):
        for area, raw in (
            ('drafts', b'{"text":"first","text":"wrong"}'),
            ('drafts', b'{"text":"first","request_id":"' + b'd'*32 + b'","request_id":"' + b'e'*32 + b'"}'),
            ('actions', b'{"title":"first","title":"wrong","text":"synthetic"}'),
            ('actions', b'{"title":"first","text":"synthetic","request_id":"' + b'd'*32 + b'","request_id":"' + b'e'*32 + b'"}')):
            with self.subTest(area=area):
                self.assertEqual(self.call('POST', '/'+area, raw)[0], 400)
        status, snapshot = self.call('GET', '')
        self.assertEqual(status, 200)
        self.assertEqual(snapshot['actions'], [])
        self.assertEqual(snapshot['drafts'], [])
        self.assertFalse((self.root.parent / (self.root.name + '.artifacts')).exists())
