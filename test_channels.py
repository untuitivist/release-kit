import argparse
import base64
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import distribution
from publisher import publish
from releasekit import Updater


class Channels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = self.root / 'publisher.json'
        self.targets = [dict(type='local', name=name, path=name) for name in ('primary', 'backup')]
        self.config = dict(app='demo', artifacts=['app.zip'], publishers=self.targets, sources=self.targets)
        self.client = json.loads(Path(__file__).with_name('example.json').read_text())
        self.client.update(app='demo', sources=self.targets)
        shutil.copy(Path(__file__).with_name('example.py'), self.root)
        with zipfile.ZipFile(self.root / 'app.zip', 'w') as package:
            package.writestr('index.html', 'Hello')

    def ship(self, action='publish', target=None, retry=False):
        self.cfg.write_text(json.dumps(self.config))
        return publish(self.cfg, argparse.Namespace(action=action, target=target, version='v1.0.0',
                                                    origin='primary', retry_failed=retry))

    def test_required_failure_retry_sync_and_fallback(self):
        self.targets[1]['type'] = 'missing'
        with self.assertRaises(RuntimeError):
            self.ship()
        self.assertFalse((self.root / 'primary/stable.json').exists())
        self.targets[1]['type'] = 'local'
        self.ship(retry=True)
        self.targets.append(dict(type='local', name='archive', path='archive'))
        self.ship('sync', ['archive'])
        self.assertEqual((self.root / 'archive/stable.json').read_bytes(),
                         (self.root / 'primary/stable.json').read_bytes())
        (self.root / 'primary/releases/v1.0.0/app.zip').write_bytes(b'corrupt')
        path = self.root / 'client.json'
        path.write_text(json.dumps(self.client))
        self.assertEqual(Updater(path).run('update')['current'], 'v1.0.0')

    def test_http_and_manual(self):
        self.ship()
        handler = partial(SimpleHTTPRequestHandler, directory=str(self.root / 'primary'))
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.client.update(strategy='manual', source='web', sources=[dict(type='http', name='web',
                           url='http://127.0.0.1:' + str(server.server_port))])
        info = distribution.check(self.client, self.root, None)
        distribution.download(self.client, self.root, info, self.root / 'download.zip')
        self.assertEqual((self.root / 'download.zip').read_bytes(), (self.root / 'app.zip').read_bytes())

    def test_signature(self):
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        except ImportError:
            self.skipTest('Optional cryptography library unavailable')
        key = os.urandom(32)
        public = Ed25519PrivateKey.from_private_bytes(key).public_key()
        self.config['signing_key_env'] = 'SIGN_KEY'
        self.client['public_key'] = base64.b64encode(public.public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
        with patch.dict(os.environ, SIGN_KEY=base64.b64encode(key).decode()):
            self.ship()
        self.assertTrue(distribution.check(self.client, self.root, None)['available'])
        for target in self.targets:
            path = self.root / target['name'] / 'stable.json'
            path.write_text(path.read_text().replace('v1.0.0', 'v2.0.0'))
        with self.assertRaisesRegex(RuntimeError, 'signature'):
            distribution.check(self.client, self.root, None)

    def test_object_storage(self):
        try:
            import boto3
            from moto import mock_aws
        except ImportError:
            self.skipTest('Requires boto3 and moto')
        with mock_aws():
            client = boto3.client('s3', region_name='us-east-1')
            client.create_bucket(Bucket='release-test')
            self.config['publishers'] = [dict(name='bucket', type='r2', region='us-east-1',
                                               bucket='release-test', prefix='demo')]
            self.ship()
            self.ship()
            obj = client.get_object(Bucket='release-test', Key='demo/stable.json')
            self.assertEqual(json.load(obj['Body'])['version'], 'v1.0.0')
