import json
import os
import pathlib
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fixture import Fixture
from livestatus.errors import SourceError
from livestatus.server import Server, UnixServer
from tls import make_certificates

NAGVIS_IMAGE = os.getenv('BRIDGE_NAGVIS_TEST_IMAGE')


class SocketTests(unittest.TestCase):
    def setUp(self):
        self.source = Fixture()
        self.received = []
        commands = SimpleNamespace(submit=lambda command: self.received.append(command.body))
        self.source.commands = commands
        self.server = Server(('127.0.0.1',0), self.source)
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_fragmented_utf8_and_keepalive(self):
        with socket.create_connection(self.server.server_address,timeout=3) as sock:
            with sock.makefile('rb') as stream:
                for _ in range(2):
                    request = ('GET services\nColumns: description plugin_output\n'
                               'Filter: service_description = unknown\nOutputFormat: json\n'
                               'ResponseHeader: fixed16\nKeepAlive: on\n\n').encode()
                    for offset in range(0,len(request),7):
                        sock.sendall(request[offset:offset+7])
                    header = stream.read(16)
                    self.assertEqual(header[:3],b'200')
                    self.assertEqual(json.loads(stream.read(int(header[4:15]))), [['unknown','état testé']])

    def test_write_shutdown_and_default_csv(self):
        with socket.create_connection(self.server.server_address,timeout=3) as sock:
            sock.sendall(b'GET hosts\nColumns: name\n')
            sock.shutdown(socket.SHUT_WR)
            self.assertEqual(sock.makefile('rb').read(),b'lab\nrouter\n')

    def test_source_failure_returns_503(self):
        with patch.object(self.source,'snapshot',side_effect=SourceError('Database unavailable')):
            with socket.create_connection(self.server.server_address,timeout=3) as sock:
                sock.sendall(b'GET hosts\nColumns: name\nResponseHeader: fixed16\n\n')
                self.assertEqual(sock.makefile('rb').read(16)[:3],b'503')

    @unittest.skipUnless(NAGVIS_IMAGE, 'Set BRIDGE_NAGVIS_TEST_IMAGE to run the stock PHP backend')
    def test_stock_php_backend_with_sql_only_monitoring(self):
        self.source.repository.config = None
        self.source.repository.auth_enabled = False
        directory = pathlib.Path(__file__).parent.resolve()
        result = subprocess.run(['docker', 'run', '--rm', '--network', 'host',
            '-e', f'LIVESTATUS_TEST_SOCKET=tcp:127.0.0.1:{self.server.server_address[1]}',
            '-e', 'LIVESTATUS_TEST_SQL_ONLY=1', '-v', f'{directory}:/tests:ro',
            '--entrypoint', 'php', NAGVIS_IMAGE, '/tests/stock-backend.php'],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Stock NagVis features passed', result.stdout)
        self.assertNotIn('Warning', result.stdout + result.stderr)
        self.assertEqual(self.received, [])

    @unittest.skipUnless(NAGVIS_IMAGE, 'Set BRIDGE_NAGVIS_TEST_IMAGE to run the stock PHP backend')
    def test_stock_php_backend_every_feature(self):
        directory = pathlib.Path(__file__).parent.resolve()
        result = subprocess.run(['docker','run','--rm','--network','host',
            '-e',f'LIVESTATUS_TEST_SOCKET=tcp:127.0.0.1:{self.server.server_address[1]}',
            '-v',f'{directory}:/tests:ro','--entrypoint','php',
            NAGVIS_IMAGE,'/tests/stock-backend.php'],capture_output=True,text=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('Stock NagVis features passed', result.stdout)
        self.assertNotIn('Warning', result.stdout+result.stderr)
        self.assertEqual(len(self.received), 1)
        self.assertIn('ACKNOWLEDGE_SVC_PROBLEM;lab;critical;', self.received[0])


class TransportTests(unittest.TestCase):
    @unittest.skipUnless(NAGVIS_IMAGE, 'Set BRIDGE_NAGVIS_TEST_IMAGE to run the stock PHP backend')
    def test_tls_stock_backend_and_untrusted_ca(self):
        directory = pathlib.Path(__file__).resolve().parents[1]
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        certs = make_certificates(pathlib.Path(scratch.name))
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(certs/'server.crt',certs/'server.key')
        received = []
        with Server(('127.0.0.1',0),Fixture(SimpleNamespace(submit=lambda command: received.append(command.body))),tls=tls) as server:
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                result = subprocess.run(['docker','run','--rm','--network','host',
                    '-e',f'LIVESTATUS_TEST_SOCKET=tcp-tls:127.0.0.1:{server.server_address[1]}',
                    '-e','LIVESTATUS_TEST_CA=/ca.crt','-v',f'{certs}/ca.crt:/ca.crt:ro',
                    '-v',f'{directory}/tests:/tests:ro','--entrypoint','php',
                    NAGVIS_IMAGE,'/tests/stock-backend.php'],capture_output=True,text=True,timeout=30)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                self.assertEqual(len(received),1)
                context = ssl.create_default_context()
                with socket.create_connection(server.server_address) as sock, self.assertRaises(ssl.SSLCertVerificationError):
                    context.wrap_socket(sock,server_hostname='localhost')
            finally:
                server.shutdown()
                thread.join()

    def test_unix_transport_and_error_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(pathlib.Path(directory)/'live.sock')
            with UnixServer(path,Fixture()) as server:
                thread = threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                try:
                    for request, code in [('GET hosts\nColumns: name',200),('GET missing',404),
                                          ('GET hosts\nTimelimit: 0',413),
                                          ('GET hosts\nWaitObject: absent\nWaitTimeout: 1',452)]:
                        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
                            sock.connect(path)
                            sock.sendall((request+'\nResponseHeader: fixed16\n\n').encode())
                            self.assertEqual(int(sock.makefile('rb').read(16)[:3]),code)
                finally:
                    server.shutdown()
                    thread.join()
