"""Keep the protocol reusable and the production provider isolated."""
import ast
import dataclasses
import json
import pathlib
import socket
import subprocess
import sys
import threading
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'files'))
from livestatus.contracts import ExternalCommand, QuerySpec
from livestatus.errors import QueryError
from livestatus.server import Server
from livestatus.service import QueryService, query


class MemorySnapshot:
    """Normalized data only: no SQL schema, raw rows or Centreon identifiers."""
    catalog = {'hosts': {'name': 'string', 'state': 'int', 'last_check': 'int'},
               'audit': {'message': 'string'}}

    def __init__(self, state=0, audit=()):
        self.state, self.audit = state, audit

    def view(self, user=None):
        return {'hosts': [] if user == 'denied' else
                [dict(name='agent', state=self.state, last_check=self.state)],
                'audit': list(self.audit)}


class MemoryProvider:
    def __init__(self):
        self.current = MemorySnapshot()
        self.specs, self.commands, self.triggers = [], [], []
        self.refreshes = 0

    def snapshot(self):
        return self.current

    def refresh(self):
        self.refreshes += 1
        self.current = MemorySnapshot(state=1)
        return self.current

    def materialize(self, spec, snapshot):
        self.specs.append(spec)
        if spec.table == 'audit':
            return MemorySnapshot(snapshot.state, [dict(message='loaded on demand')])
        return snapshot

    def event_token(self, trigger, snapshot):
        self.triggers.append(trigger)
        return ('opaque token', snapshot.state)

    def command(self, command):
        self.commands.append(command)


class LayerTests(unittest.TestCase):
    def test_core_imports_without_provider_or_database_driver(self):
        directory = pathlib.Path(__file__).resolve().parents[1] / 'files'
        core = directory / 'livestatus'
        for path in core.glob('*.py'):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    modules = [node.module]
                else:
                    continue
                for module in modules:
                    self.assertIn(module.split('.')[0], sys.stdlib_module_names | {'livestatus'}, str(path))
        # Check a fresh interpreter, with prohibited imports actively rejected.
        script = '''
import importlib.abc
import sys
class BlockProvider(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('providers', 'pymysql'):
            raise ImportError('Protocol cannot import a provider or database driver')
sys.meta_path.insert(0, BlockProvider())
from livestatus import client, contracts, errors, lql, server, service, waiting
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=directory,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_normalized_queries_authorization_and_provider_demand_loading(self):
        provider = MemoryProvider()
        self.assertEqual(query(provider, 'GET hosts\nColumns: name\nStats: state = 0'), [['agent', 1]])
        self.assertEqual(query(provider, 'GET hosts\nColumns: name\nAuthUser: denied'), [])
        self.assertEqual(query(provider, 'GET audit\nColumns: message\nFilter: message ~ demand'),
                         [['loaded on demand']])
        self.assertEqual(provider.specs[-1], QuerySpec('audit', ('message ~ demand',), True, 0))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            provider.specs[-1].table = 'hosts'

    def test_socket_wait_uses_opaque_tokens_without_resource_ids(self):
        provider = MemoryProvider()
        with Server(('127.0.0.1', 0), provider) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with socket.create_connection(server.server_address, timeout=3) as sock:
                    sock.sendall(b'GET hosts\nColumns: name state\nWaitObject: agent\n'
                                 b'WaitTrigger: check\nWaitTimeout: 1000\n'
                                 b'OutputFormat: json\nResponseHeader: fixed16\n\n')
                    with sock.makefile('rb') as stream:
                        header = stream.read(16)
                        self.assertEqual(header[:3], b'200')
                        self.assertEqual(json.loads(stream.read(int(header[4:15]))), [['agent', 1]])
                self.assertEqual(provider.refreshes, 1)
                self.assertEqual(set(provider.triggers), {'check'})
            finally:
                server.shutdown()
                thread.join()

    def test_commands_are_validated_before_provider_dispatch(self):
        provider = MemoryProvider()
        service = QueryService(provider)
        service.command('COMMAND [1000] ENABLE_NOTIFICATIONS')
        self.assertEqual(provider.commands, [ExternalCommand('[1000] ENABLE_NOTIFICATIONS', 'ENABLE_NOTIFICATIONS')])
        for line in ('COMMAND [1000] ENABLE_NOTIFICATIONS\nInjected',
                     'COMMAND [1000] ENABLE_NOTIFICATIONS;bad\x00value'):
            with self.assertRaises(QueryError):
                service.command(line)
        self.assertEqual(len(provider.commands), 1)
