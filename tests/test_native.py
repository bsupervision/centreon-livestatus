"""Native listeners and health checks use the same environment settings."""
import os
import pathlib
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fixture import Fixture
from livestatus.client import request
from livestatus.server import configured_server
from providers.centreon.health import healthcheck
from tls import make_certificates

ROOT = pathlib.Path(__file__).resolve().parents[1]


class NativeTests(unittest.TestCase):
    def check_listener(self, environment):
        source = Fixture()
        source.repository.config = None
        source.repository.auth_enabled = False
        source.repository.raw['instances'][0]['last_alive'] = int(time.time())
        with patch.dict(os.environ, environment, clear=True):
            with configured_server(source) as server:
                self.assertEqual(server.server_address[0], environment['LIVESTATUS_BIND_ADDRESS'])
                os.environ['LIVESTATUS_PORT'] = str(server.server_address[1])
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    self.assertEqual(request('GET hosts\nColumns: name'), [['lab'], ['router']])
                    healthcheck()
                finally:
                    server.shutdown()
                    thread.join()

    def test_native_tcp_binds_configured_address_and_healthcheck_uses_assigned_port(self):
        self.check_listener({'LIVESTATUS_BIND_ADDRESS': '127.0.0.2', 'LIVESTATUS_PORT': '0'})

    def test_healthcheck_connects_to_loopback_for_a_wildcard_listener(self):
        self.check_listener({'LIVESTATUS_BIND_ADDRESS': '0.0.0.0', 'LIVESTATUS_PORT': '0'})

    def test_native_tls_on_configured_address_and_port(self):
        with tempfile.TemporaryDirectory() as directory:
            certs = make_certificates(pathlib.Path(directory))
            self.check_listener({'LIVESTATUS_BIND_ADDRESS': '127.0.0.2', 'LIVESTATUS_PORT': '0',
                                 'LIVESTATUS_TLS_CERT': str(certs/'server.crt'),
                                 'LIVESTATUS_TLS_KEY': str(certs/'server.key'),
                                 'LIVESTATUS_TLS_CA': str(certs/'ca.crt'),
                                 'LIVESTATUS_TLS_SERVER_NAME': 'localhost'})

    def test_native_certificate_permissions_and_idempotence(self):
        with tempfile.TemporaryDirectory() as directory:
            certs = pathlib.Path(directory)/'tls'
            command = ['python3', str(ROOT/'scripts/certificates.py'), '--directory', str(certs),
                       '--hostname', 'native.example.net', '--group-readable']
            self.assertIn('Certificates updated', subprocess.check_output(command, text=True))
            self.assertEqual(certs.stat().st_mode & 0o777, 0o750)
            self.assertEqual((certs/'server.key').stat().st_mode & 0o777, 0o640)
            self.assertEqual((certs/'ca.key').stat().st_mode & 0o777, 0o600)
            ca = (certs/'ca.crt').read_bytes()
            self.assertIn('Certificates unchanged', subprocess.check_output(command, text=True))
            self.assertEqual((certs/'ca.crt').read_bytes(), ca)
            subprocess.run(['openssl', 'verify', '-CAfile', str(certs/'ca.crt'),
                            '-verify_hostname', 'native.example.net', str(certs/'server.crt')],
                           check=True, capture_output=True)
